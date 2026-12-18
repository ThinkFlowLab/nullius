"""Stage 5, `loop.py compare`: a new run against the round's run or baseline, the verdict of D7, the stop rule."""
from __future__ import annotations

import argparse
import collections
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

import leftout
from classifying import classes_of, cross_check, failure_groups, found_counts, found_values, pairs_of, read_rows
from found import Rule, load_rules, refuse_check_readers
from reading import adapter_of, analyze, health
from rounds import (STOP_RULE, LoopError, call_runs, ledger_round, load_ledger, now, open_round, read_input, read_json,
                    recorded_amount, save_ledger, write_json)
from pricing import describe, price_of, task_costs, usd
from stats import binomial_two_sided, fisher_two_sided, verdict
from trials import TrialRow, solved_tasks, trial_dirs

TARGET_TRIALS = 3
PRINTED_TASKS = 15
REPORT_NOT_READ = "this version does not read the agent's report in the new run"
GROUP_MIN_TRIALS = 3


def page_labels(before_job: str, new_job: str) -> Tuple[str, str]:
    """The names of the two runs on the round page: their job folders, or before and new when the names are equal."""
    if before_job and new_job and before_job != new_job:
        return before_job, new_job
    return "before", "new"


def rate_of(run: dict) -> dict:
    return {"rate": run["pass_rate"], "standard_error": run["standard_error"], "tasks": run["tasks"],
            "trials": run["trials"], "trials_passed": run["trials_passed"]}


def plural(n: int, noun: str) -> str:
    return noun if n == 1 else noun + "s"


def passes(rows: List[TrialRow]) -> dict:
    return {"trials": len(rows), "passed": sum(r.passed for r in rows)}


@dataclass(frozen=True)
class Coverage:
    """The trials per selected task that a set of trials holds, against the selection's repeats."""
    repeat: int
    per_task: int
    complete: bool
    held: str


def coverage_of(selection: dict, rows: List[TrialRow]) -> Coverage:
    """The fewest trials any selected task has in `rows`; the selection is complete when that reaches its repeats."""
    pooled = collections.Counter(r.task for r in rows)
    chosen = selection["targets"] + selection["guards"] + selection["canaries"]
    per_task = min((pooled[t] for t in chosen), default=0)
    repeat = int(selection["repeat"])
    held = (f"{per_task} of the {repeat} trials per task" if per_task <= repeat
            else f"{per_task} trials per task, over the {repeat} the selection asks")
    return Coverage(repeat=repeat, per_task=per_task, complete=per_task >= repeat, held=held)


def targets_of(selection: Optional[dict], before: List[TrialRow], new: List[TrialRow]) -> dict:
    """D7.3: passes of the target tasks' trials before and after, with Fisher's exact test once the new trials
    complete the selection."""
    targets = set((selection or {}).get("targets") or [])
    if selection is None or not targets:
        return {"tasks": 0, "before": None, "after": None, "p": None, "verdict": None,
                "text": "no targets were selected in this round, so no trials of targets are compared"}
    b = passes([r for r in before if r.task in targets])
    a = passes([r for r in new if r.task in targets])
    coverage = coverage_of(selection, new)
    if not coverage.complete:
        return {"tasks": len(targets), "before": b, "after": a, "p": None, "verdict": None,
                "text": f"not tested: the selection is not complete, with {coverage.held}"}
    p = fisher_two_sided(b["passed"], b["trials"] - b["passed"], a["passed"], a["trials"] - a["passed"])
    share = lambda x: x["passed"] / x["trials"] if x["trials"] else 0.0
    return {"tasks": len(targets), "before": b, "after": a, "p": p,
            "verdict": verdict(p, share(a) > share(b), share(a) < share(b)),
            "text": f"{len(targets)} tasks: {b['trials']} trials before and {a['trials']} after, "
                    f"{b['trials'] + a['trials']} trials in all; Fisher's exact two-sided test gives p = {p:.3g}"}


def predictions_of(predictions: List[dict], new: List[TrialRow]) -> List[dict]:
    """Each prediction of stage 3 beside its result in the new run: the passes of its tasks for an effect on the
    outcome, a note for an effect on the report."""
    out = []
    for pred in predictions:
        if pred.get("effect") == "report":
            out.append(dict(pred, result={"note": REPORT_NOT_READ}))
            continue
        if pred.get("effect") != "outcome":
            raise LoopError(f"a prediction of {pred.get('candidate')} names no effect; record the answer of stop 1 again")
        tasks = set(pred["tasks"])
        out.append(dict(pred, result=dict(passes([r for r in new if r.task in tasks]), tasks=len(tasks))))
    return out


def won_and_lost(before: List[TrialRow], new: List[TrialRow], predictions: List[dict]) -> dict:
    """The names of the won and the lost tasks, and for each won task the candidates whose prediction named it."""
    sb, sn = solved_tasks(before)[0], solved_tasks(new)[0]
    common = set(sb) & set(sn)
    won = sorted(t for t in common if sn[t] and not sb[t])
    predicted = {t: [{"candidate": p["candidate"], "cause": p["cause"]} for p in predictions
                     if p.get("effect") == "outcome" and t in p["tasks"]]
                 for t in won}
    named = {t: who for t, who in predicted.items() if who}
    unnamed = [t for t in won if t not in named]
    return {"won": won, "lost": sorted(t for t in common if sb[t] and not sn[t]), "predicted": named,
            "named_by_no_prediction": {"count": len(unnamed), "tasks": unnamed}}


def won_and_lost_line(record: dict) -> str:
    """The one line `compare` prints for the names of the won and the lost tasks: the first PRINTED_TASKS of each
    list and a count of the rest, where result.json holds them all."""
    shown = []
    for task in record["won"][:PRINTED_TASKS]:
        who = record["predicted"].get(task) or []
        inside = ", ".join(f"{c['candidate']}: {c['cause']}" for c in who) or "no prediction named it"
        shown.append(f"{task} ({inside})")
    rest = len(record["won"]) - len(shown)
    if rest:
        shown.append(f"and {rest} more")
    lost = record["lost"][:PRINTED_TASKS]
    lost_rest = len(record["lost"]) - len(lost)
    if lost_rest:
        lost = lost + [f"and {lost_rest} more"]
    return (f"won tasks: {'; '.join(shown) or 'none'}; lost tasks: {', '.join(lost) or 'none'}; "
            f"{record['named_by_no_prediction']['count']} of the won named by no prediction")


def found_on_both(rules: List[Rule], shared: Set[str], runs: List[Tuple[str, List[TrialRow], Dict[str, str]]]) -> dict:
    """Each found class, as found-classes.json holds it now, counted on the trials of the shared tasks of each run."""
    kept = [(label, [r for r in rows if r.task in shared], classes) for label, rows, classes in runs]
    return {rule.id: dict({"meaning": rule.meaning, "file": rule.file},
                          **{label: dict(found_counts(found_values(rule, rows), classes), counted_trials=len(rows))
                             for label, rows, classes in kept})
            for rule in rules}


def trial_spent(entry: dict) -> float:
    """What the round's trial runs cost, from the list of them in the ledger. A run whose trials do not all report
    a cost counts only with the person's figure for it."""
    total = 0.0
    for t in entry.get("trial_runs") or []:
        if not t.get("cost_complete", True) and t.get("cost_from") != "the person":
            raise LoopError(f"the money the trial run {t['job_dir']} spent is unknown: some of its trials report no "
                            "cost. Record it again with loop.py decide --stop 2 and --trial-cost-usd.")
        total += recorded_amount(t.get("cost_usd"), f"ledger.json, the cost of the trial run {t.get('job_dir')},")
    return total


def spent_in_round(entry: dict, record: dict, new_dir: str, new_cost: Optional[float]) -> Optional[float]:
    """What the round's runs cost: every trial run, and the new run unless it is one of them or the round's own
    run. None when the new run reports no cost."""
    total = trial_spent(entry)
    known = {t["job_dir"] for t in entry.get("trial_runs") or []} | {record["run"]["job_dir"]}
    if new_dir not in known:
        if new_cost is None:
            return None
        total += new_cost
    return total


def stop_rule(result_verdict: str, groups: List[dict], budget: float, spent: Optional[float],
              costs: Dict[str, float]) -> dict:
    big = [g for g in groups if g["trials"] >= GROUP_MIN_TRIALS]
    reasons, not_checked = [], []
    if result_verdict == "noise" and not big:
        reasons.append(f"the verdict is noise and no group of the new run has {GROUP_MIN_TRIALS} failing trials or more")
    cheapest = None
    if big:
        priced = [(g, price_of(g["task_names"], TARGET_TRIALS, [costs])) for g in big]
        known = [(g, p) for g, p in priced if p.usd is not None]
        group, price = min(known, key=lambda gp: gp[1].usd) if known else priced[0]
        cheapest = {"group": group["id"], "what": f"a trial run of the {price.tasks} tasks of {group['id']}, "
                    f"{TARGET_TRIALS} trials each", "usd": price.usd, "trials": price.trials,
                    "unpriced_tasks": price.unpriced_tasks, "text": describe(price)}
    left = budget - spent if spent is not None else None
    if left is None:
        not_checked.append("the budget: the money this round spent is unknown, because some trials report no cost")
    elif cheapest is not None:
        if cheapest["usd"] is None:
            not_checked.append("the budget: no trial of the groups' tasks reports a cost")
        elif left < cheapest["usd"]:
            reasons.append(f"the budget left, {usd(left)}, is under the price of the cheapest option, "
                           f"{usd(cheapest['usd'])}")
    return {"rule": STOP_RULE, "stop": bool(reasons), "reasons": reasons, "not_checked": not_checked,
            "groups_of_3_or_more": len(big), "budget_usd": budget, "spent_usd": spent, "left_usd": left,
            "cheapest_option": cheapest}


def cmd_compare(args: argparse.Namespace) -> None:
    adapter = adapter_of(args.loop)
    round_dir = open_round(args.loop)
    record = read_input(round_dir)
    if record.get("stop_rule") != STOP_RULE:
        raise LoopError("the stop rule of this round, recorded in input.json when read started it, is not the stop "
                        "rule of this version of the skill; keep this loop folder as it is and start a new loop folder")
    threshold = float(record["pass_threshold"])
    against = record["run"] if args.against == "run" else record["baseline"]
    if against is None:
        raise LoopError(f"{os.path.basename(round_dir)} has no baseline; compare --against run, or read the run "
                        "again with --baseline")
    rules = load_rules(args.loop)
    hidden = record["eval_info"] == "hidden"
    checked = health("new", args.new, threshold, hidden)
    if checked.refused:
        raise LoopError("the new run is not analysable, so it is not compared:\n  " + "\n  ".join(checked.refused))
    if checked.agents != [adapter.agent]:
        raise LoopError(f"adapter.json is for the agent {adapter.agent!r}, and the trials of the new run name "
                        + ", ".join(repr(a) for a in checked.agents))
    if hidden:
        refuse_check_readers(rules, trial_dirs(against["job_dir"]) + trial_dirs(checked.dir))

    metrics_path = os.path.join(round_dir, "compare-metrics.json")
    labels = page_labels(os.path.basename(against["job_dir"]), checked.job)
    printed = analyze([(labels[0], against["job_dir"]), (labels[1], args.new)], threshold, metrics_path)
    print(f"run-analysis wrote {metrics_path}" if hidden else printed)
    metrics = read_json(metrics_path)
    runs: Dict[str, dict] = dict(zip(("before", "new"), metrics["runs"]))
    new_dir = runs["new"]["dir"]
    all_before, all_new = read_rows(against["job_dir"], threshold), read_rows(new_dir, threshold)
    cross_check(metrics_path, [(labels[0], all_before), (labels[1], all_new)])
    left = leftout.load(round_dir)
    before_rows, new_rows = left.unflagged(all_before), left.unflagged(all_new)

    left_out_any = len(before_rows) < len(all_before) or len(new_rows) < len(all_new)
    pairs = pairs_of(before_rows, new_rows)
    won, lost = pairs["won"], pairs["lost"]
    p = binomial_two_sided(won, lost)
    result_verdict = verdict(p, won > lost, lost > won)
    ledger = load_ledger(args.loop)
    entry = ledger_round(ledger, os.path.basename(round_dir))
    classes, signatures = classes_of(new_rows, adapter.limits, hidden)
    groups = failure_groups(new_rows, classes, signatures, set())
    # the tasks the verdict pairs, as cross_check counts them
    shared = set(solved_tasks(before_rows)[0]) & set(solved_tasks(new_rows)[0])
    found = found_on_both(rules, shared, [("before", before_rows, classes_of(before_rows, adapter.limits, hidden)[0]),
                                          ("new", new_rows, classes)])
    missing = sum(r.cost_usd is None for r in all_new)
    recorded = sum(r.cost_usd for r in all_new if r.cost_usd is not None)
    if args.new_cost_usd is not None and not missing:
        raise LoopError("every trial of the new run reports its cost; --new-cost-usd is for a run whose trials do not")
    if args.new_cost_usd is not None and args.new_cost_usd < recorded:
        raise LoopError(f"--new-cost-usd {usd(args.new_cost_usd)} is under the recorded {usd(recorded)}")
    new_cost = (args.new_cost_usd if missing else recorded) if all_new else None
    spent = spent_in_round(entry, record, new_dir, new_cost)
    rule = stop_rule(result_verdict, groups, float(record["budget_usd"]), spent, task_costs(new_rows))
    result = {
        "schema": "run-to-fix.result/v1", "created": now(), "round": os.path.basename(round_dir),
        "eval_info": record["eval_info"], "rewards": record["rewards"],
        "counts": "tasks for pairs; a task is solved when at least half of its trials pass. Trials for targets. "
                  "pass_rate counts every task, its outside_left_out the trials outside the tasks of left_out; pairs "
                  "and what follows leave out the tasks of left_out",
        "against": {"label": args.against, "job_dir": against["job_dir"]}, "new": {"spec": args.new, "job_dir": new_dir},
        "pass_rate": dict({"before": rate_of(runs["before"]), "new": rate_of(runs["new"])},
                          **({"outside_left_out": {"before": passes(before_rows), "new": passes(new_rows)}}
                             if left_out_any else {})),
        "pairs": pairs,
        "won_and_lost": won_and_lost(before_rows, new_rows, entry.get("predictions") or []),
        "left_out": {"tasks": sorted({r.task for r in all_before + all_new} & set(left.tasks)),
                     "trials": {"before": len(all_before) - len(before_rows), "new": len(all_new) - len(new_rows)}},
        "test": {"name": "exact two-sided binomial test on won and lost tasks", "p": p}, "verdict": result_verdict,
        "targets": targets_of(entry.get("selection"), before_rows, new_rows),
        "predictions": predictions_of(entry.get("predictions") or [], new_rows),
        "groups": [{k: g[k] for k in ("id", "class", "signature", "trials", "tasks", "task_names")} for g in groups],
        "found_classes": found,
        "stop_rule": rule,
    }
    report = os.path.join(round_dir, "report.html")
    call_runs(["render", metrics_path, "--out", report])
    write_json(os.path.join(round_dir, "result.json"), result)
    entry["result"] = {"verdict": result_verdict, "p": p, "won": won, "lost": lost, "stop": rule["stop"],
                       "reasons": rule["reasons"], "file": os.path.join(os.path.basename(round_dir), "result.json")}
    save_ledger(args.loop, ledger)

    for label in ("before", "new"):
        r = result["pass_rate"][label]
        print(f"pass rate {label}: {r['rate']:.3f}, standard error {r['standard_error']:.3f}, "
              f"over {r['tasks']} tasks ({r['trials_passed']} of {r['trials']} trials passed)")
    if left_out_any:
        out = result["pass_rate"]["outside_left_out"]
        flagged = len(result["left_out"]["tasks"])
        dropped = result["left_out"]["trials"]
        print(f"pass rates count every task, the {flagged} flagged {plural(flagged, 'task')} included "
              f"({dropped['before']} {plural(dropped['before'], 'trial')} before, {dropped['new']} new); outside "
              f"{'it' if flagged == 1 else 'them'}, {out['before']['passed']} of {out['before']['trials']} trials "
              f"passed before and {out['new']['passed']} of {out['new']['trials']} new")
    pr = result["pairs"]
    print(f"tasks on both: {pr['common_tasks']}; solved by both {pr['both']}, won {won}, lost {lost}, "
          f"neither {pr['neither']}")
    print(f"verdict: {result_verdict} (exact two-sided binomial test on won and lost, p = {p:.3g})")
    print(won_and_lost_line(result["won_and_lost"]))
    print(f"targets: {result['targets']['text']}")
    for rid, f in found.items():
        print(f"found class {rid} on {len(shared)} shared tasks: " + "; ".join(
            f"{x} {f[x]['trials']} of {f[x]['counted_trials']} trials, {f[x]['failing_trials']} failing, "
            f"{f[x]['unreadable']} unreadable" for x in ("before", "new")))
    if rule["cheapest_option"] is not None:
        print(f"cheapest option: {rule['cheapest_option']['what']}, {rule['cheapest_option']['text']}")
    print("stop rule: " + ("stop: " + "; ".join(rule["reasons"]) if rule["stop"] else "go on")
          + ("" if not rule["not_checked"] else "; not checked: " + "; ".join(rule["not_checked"])))
    print(f"wrote {round_dir}: compare-metrics.json, result.json, report.html (its prose slots are open: fill them "
          "with runs.py render --slots, then runs.py check)")
