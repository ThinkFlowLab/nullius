"""Stage 2, `loop.py classify`: one class and signature per trial, the groups, their warnings, extra columns."""
from __future__ import annotations

import argparse
import collections
import csv
import os
from typing import Dict, List, Optional, Set, Tuple

import leftout
from adapter import Adapter, Limits
from found import UNREADABLE, Rule, apply, load_rules, refuse_check_readers
from reading import adapter_of
from rounds import LoopError, open_round, read_input, read_json, run_command, write_json, write_paid
from trials import (CLASSES, Signature, TrialRow, classify, cut_at_word, read_trial, rules_off, signature, solved_tasks,
                    trial_dirs)

FREQUENT_MIN_TRIALS = 3
FREQUENT_MIN_SHARE = 0.05
PRINTED_SIGNATURE_CHARS = 110
BASE_COLUMNS = ["trial", "task", "class", "signature", "reward", "pair", "left_out", "cost_usd", "model_calls",
                "agent_s", "max_completion_tokens", "exception_type", "eval_info", "rewards"]
HYPOTHESIS = "a group is a hypothesis until its trials are read"


def read_rows(job_dir: str, threshold: float) -> List[TrialRow]:
    return [read_trial(d, threshold) for d in trial_dirs(job_dir)]


def classes_of(rows: List[TrialRow], limits: Limits, hidden: bool) -> Tuple[Dict[str, str], Dict[str, Signature]]:
    """The class and the signature of each trial, by trial name; `hidden` is the round's eval info."""
    classes, signatures = {}, {}
    for row in rows:
        cls = classify(row, limits)
        classes[row.trial], signatures[row.trial] = cls, signature(row, cls, hidden)
    return classes, signatures


def found_values(rule: Rule, rows: List[TrialRow]) -> Dict[str, str]:
    """The value of a found class on each trial, by trial name."""
    return {row.trial: apply(rule, row.dir) for row in rows}


def left_out_counts(rows: List[TrialRow], left: leftout.LeftOut) -> Dict[str, dict]:
    """The trials and tasks of the run left out of the search, by reason."""
    out: Dict[str, dict] = {}
    for reason in sorted({left.reason(r) for r in rows} - {""}):
        mine = [r for r in rows if left.reason(r) == reason]
        out[reason] = {"tasks": len({r.task for r in mine}), "trials": len(mine)}
    return out


def found_counts(values: Dict[str, str], classes: Dict[str, str]) -> dict:
    """The trials a found class matches, the failing ones among them, and the files it could not read."""
    return {"trials": sum(v == "1" for v in values.values()),
            "failing_trials": sum(v == "1" and classes[t] != "pass" for t, v in values.items()),
            "unreadable": sum(v == UNREADABLE for v in values.values())}


def pair_of(task: str, run_solved: Dict[str, bool], base_solved: Optional[Dict[str, bool]]) -> str:
    if base_solved is None or task not in base_solved:
        return ""
    r, b = run_solved[task], base_solved[task]
    return "both" if r and b else "run_only" if r else "baseline_only" if b else "neither"


def pairs_of(before: List[TrialRow], new: List[TrialRow]) -> dict:
    """The tasks both runs hold, by whether each run solved them: the rule of run-analysis, as cross_check holds."""
    sb, sn = solved_tasks(before)[0], solved_tasks(new)[0]
    common = set(sb) & set(sn)
    return {"common_tasks": len(common), "both": sum(sb[t] and sn[t] for t in common),
            "won": sum(sn[t] and not sb[t] for t in common), "lost": sum(sb[t] and not sn[t] for t in common),
            "neither": sum(not sb[t] and not sn[t] for t in common)}


def cross_check(metrics_path: str, runs: List[Tuple[str, List[TrialRow]]]) -> None:
    """Stop when the counts of these trial readers and of run-analysis differ. `runs` is in the order of
    `runs.py analyze`, so a pair is first against second."""
    metrics = read_json(metrics_path)
    name = os.path.basename(metrics_path)
    by_label = {r["label"]: r for r in metrics["runs"]}
    problems = []
    for label, got in runs:
        mine = (len(got), sum(r.passed for r in got))
        theirs = (by_label[label]["trials"], by_label[label]["trials_passed"])
        if mine != theirs:
            problems.append(f"{label}: trials and passes {mine} here, {theirs} in {name}")
    if len(runs) == 2:
        (first, a), (second, b) = runs
        pairs = pairs_of(a, b)
        mine_p = (pairs["both"], pairs["lost"], pairs["won"], pairs["neither"])
        pair = metrics["pairs"][0]
        theirs_p = (pair["both"], pair["first_only"], pair["second_only"], pair["neither"])
        if mine_p != theirs_p:
            problems.append(f"pairs (both, {first} only, {second} only, neither) {mine_p} here, {theirs_p} in {name}")
    if problems:
        raise LoopError("the trials read here disagree with run-analysis, so nothing is written: " + "; ".join(problems))


def agent_classes(adapter: Adapter, round_dir: str, job_dir: str, timeout_s: float) -> dict:
    line = adapter.commands["classes"]
    if line is None:
        return {"ran": False, "reason": "commands.classes is null: the agent's own classes did not run", "trials": {}}
    out_json = os.path.join(round_dir, "agent-classes.json")
    values = {"job_dir": job_dir, "out_json": out_json}
    # without a checkout, the agent's classes run in the loop folder; they read only the job
    cwd = adapter.checkout or os.path.dirname(round_dir)
    if "classes" in adapter.paid:
        path = write_paid(round_dir, "classes", line, values, cwd)
        return {"ran": False, "reason": f"commands.classes costs money: written to {path}, not started", "trials": {}}
    ran = run_command(line, values, cwd, os.path.join(round_dir, "logs", "classes.log"), timeout_s)
    if ran.code != 0:
        status = "did not finish in time" if ran.code is None else f"exited with code {ran.code}"
        raise LoopError(f"commands.classes {status}; the log is {ran.log}:\n{ran.tail}")
    data = read_json(out_json)
    trials = data.get("trials") if isinstance(data, dict) else None
    if not isinstance(trials, dict) or not all(
            isinstance(v, dict) and isinstance(v.get("classes", []), list) and isinstance(v.get("flags", []), list)
            for v in trials.values()):
        raise LoopError(f"{out_json} must be {{\"trials\": {{\"<trial_name>\": {{\"classes\": [...], \"flags\": [...]}}}}}}")
    return {"ran": True, "reason": None, "trials": trials}


def warnings_of(group_rows: List[TrialRow], failures: int, by_task: Dict[str, List[TrialRow]],
                suspects: Set[str]) -> List[dict]:
    out = []
    n = len(group_rows)
    if n >= FREQUENT_MIN_TRIALS and n >= FREQUENT_MIN_SHARE * failures:
        out.append({"kind": "frequent", "trials": n,
                    "text": f"{n} of {failures} failing trials share this signature. Read two or three of them."})
    tasks = sorted({r.task for r in group_rows})
    mine = [t for t in tasks if t in suspects]
    if mine:
        out.append({"kind": "fails_on_baseline", "tasks": len(mine), "suspects": mine,
                    "text": f"{len(mine)} of the {len(tasks)} tasks of this group fail on the run and on the baseline. "
                            "Run /find-flawed-tasks on the run and the baseline; a suspect with no accepted flag "
                            "stays in this search for an agent cause."})
    repeated = [t for t in tasks if len(by_task[t]) > 1]
    every = [t for t in repeated if not any(r.passed for r in by_task[t])]
    if every:
        out.append({"kind": "fails_in_every_repeat", "tasks": len(every),
                    "text": f"{len(every)} of the {len(tasks)} tasks of this group fail in every one of their trials."})
    return out


def cmd_classify(args: argparse.Namespace) -> None:
    adapter = adapter_of(args.loop)
    round_dir = open_round(args.loop)
    record = read_input(round_dir)
    rules: List[Rule] = load_rules(args.loop)
    hidden = record["eval_info"] == "hidden"
    no_rewards = record["rewards"] == "hidden"
    threshold = float(record["pass_threshold"])
    left = leftout.load(round_dir)
    rows = read_rows(record["run"]["job_dir"], threshold)
    if hidden:
        refuse_check_readers(rules, [r.dir for r in rows])
    base_rows = read_rows(record["baseline"]["job_dir"], threshold) if record["baseline"] else None
    cross_check(os.path.join(round_dir, "metrics.json"),
                ([("baseline", base_rows)] if base_rows is not None else []) + [("run", rows)])
    agent = agent_classes(adapter, round_dir, record["run"]["job_dir"], args.command_timeout_s)

    run_solved, _ = solved_tasks(rows)
    base_solved = solved_tasks(base_rows)[0] if base_rows is not None else None
    own_classes = sorted({c for v in agent["trials"].values() for c in v.get("classes", [])})
    own_flags = sorted({f for v in agent["trials"].values() for f in v.get("flags", [])})
    columns = ([c for c in BASE_COLUMNS if not (no_rewards and c == "reward")] + [f"found:{r.id}" for r in rules]
               + [f"agent_class:{c}" for c in own_classes] + [f"agent_flag:{f}" for f in own_flags])

    classes, signatures = classes_of(rows, adapter.limits, hidden)
    found = {r.id: found_values(r, rows) for r in rules}
    table = []
    for row in rows:
        cls, sig = classes[row.trial], signatures[row.trial].text
        cells = {"trial": row.trial, "task": row.task, "class": cls, "signature": sig,
                 "pair": pair_of(row.task, run_solved, base_solved),
                 "left_out": left.reason(row),
                 "cost_usd": "" if row.cost_usd is None else row.cost_usd,
                 "model_calls": "" if row.model_calls is None else row.model_calls,
                 "agent_s": "" if row.agent_s is None else round(row.agent_s, 1),
                 "max_completion_tokens": "" if row.max_completion_tokens is None else row.max_completion_tokens,
                 "exception_type": row.exception_type or "",
                 "eval_info": record["eval_info"], "rewards": record["rewards"]}
        if not no_rewards:
            cells["reward"] = "" if row.reward is None else row.reward
        for rule in rules:
            cells[f"found:{rule.id}"] = found[rule.id][row.trial]
        own = agent["trials"].get(row.trial) or {}
        for c in own_classes:
            cells[f"agent_class:{c}"] = int(c in own.get("classes", []))
        for f in own_flags:
            cells[f"agent_flag:{f}"] = int(f in own.get("flags", []))
        table.append(cells)

    searched = left.searched(rows)
    failing = [r for r in searched if classes[r.trial] != "pass"]
    suspects = sorted(t for t in run_solved if pair_of(t, run_solved, base_solved) == "neither" and t not in left.tasks)
    groups = failure_groups(searched, classes, signatures, set(suspects))
    for g in groups:
        members = set(g["trial_names"])
        g["found_classes"] = {r.id: sum(found[r.id][t] == "1" for t in members) for r in rules}
        g["agent_classes"] = {
            "classes": {c: sum(c in (agent["trials"].get(t) or {}).get("classes", []) for t in members)
                        for c in own_classes},
            "flags": {f: sum(f in (agent["trials"].get(t) or {}).get("flags", []) for t in members) for f in own_flags}}

    in_search = {r.trial for r in searched}
    with open(os.path.join(round_dir, "trials.csv"), "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(table)
    count = collections.Counter(classes.values())
    write_json(os.path.join(round_dir, "groups.json"), {
        "schema": "run-to-fix.groups/v1", "eval_info": record["eval_info"], "rewards": record["rewards"],
        "counts": "trials and classes: every trial of the run, each with one class; failures, groups, found "
                  "classes and agent classes: the trials in the search, a group being the failing ones of one signature; found_classes "
                  "and agent_classes of a group: its trials each class or flag matches; left_out: the trials and "
                  "tasks out of the search, by reason",
        "trials": len(rows), "failures": len(failing),
        "classes": {c: count[c] for c in CLASSES}, "rules_off": rules_off(adapter.limits, rows),
        "left_out": left_out_counts(rows, left),
        "suspects": [{"task": t, "pending_flag": t in left.pending} for t in suspects],
        "groups": groups,
        "found_classes": {r.id: dict({"meaning": r.meaning, "file": r.file},
                                     **found_counts({t: v for t, v in found[r.id].items() if t in in_search}, classes))
                          for r in rules},
        "agent_classes": {"ran": agent["ran"], "reason": agent["reason"],
                          "classes": {c: sum(c in v.get("classes", []) for t, v in agent["trials"].items()
                                             if t in in_search) for c in own_classes},
                          "flags": {f: sum(f in v.get("flags", []) for t, v in agent["trials"].items()
                                           if t in in_search) for f in own_flags}},
    })
    print(f"wrote {round_dir}: trials.csv, groups.json")
    print(f"{len(rows)} trials of the run, {len(rows) - len(searched)} of them left out of the search; "
          f"{len(failing)} failing trials in the search, in {len(groups)} groups; {HYPOTHESIS}")
    for c in CLASSES:
        print(f"  {c:16s} {count[c]:5d} trials")
    for g in groups[:15]:
        marks = ", ".join(w["kind"] for w in g["warnings"])
        shown = cut_at_word(g["signature"], PRINTED_SIGNATURE_CHARS)
        shown += "" if shown == g["signature"] else " ..."
        print(f"  {g['id']} {g['trials']:4d} trials  {shown}" + (f"  [{marks}]" if marks else ""))
        inside = "; ".join(f"{label}: " + ", ".join(f"{k} {n}" for k, n in counts.items() if n)
                           for label, counts in (("found", g["found_classes"]),
                                                 ("agent classes", g["agent_classes"]["classes"]),
                                                 ("agent flags", g["agent_classes"]["flags"]))
                           if any(counts.values()))
        if inside:
            print(f"        {inside}")
    if not agent["ran"]:
        print(f"  check not run: {agent['reason']}")


def failure_groups(rows: List[TrialRow], classes: Dict[str, str], signatures: Dict[str, Signature],
                   suspects: Set[str]) -> List[dict]:
    """The failing trials grouped by signature, largest first, each with its warnings."""
    _, by_task = solved_tasks(rows)
    failing = [r for r in rows if classes[r.trial] != "pass"]
    by_sig: Dict[str, List[TrialRow]] = collections.defaultdict(list)
    for r in failing:
        by_sig[signatures[r.trial].text].append(r)
    ordered = sorted(by_sig.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return [{
        "id": f"g{i + 1:02d}", "kind": "hypothesis", "class": classes[members[0].trial], "signature": sig,
        "example": signatures[members[0].trial].example, "trials": len(members),
        "tasks": len({m.task for m in members}), "trial_names": sorted(m.trial for m in members),
        "task_names": sorted({m.task for m in members}),
        "warnings": warnings_of(members, len(failing), by_task, suspects),
    } for i, (sig, members) in enumerate(ordered)]
