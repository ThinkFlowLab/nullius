#!/usr/bin/env python3
"""Join a preference-scope test to its baseline, so the memory score counts it only when the baseline is met.

    python3 catalogue/benchmarks/memory-usecases/join_baselines.py BASELINES_JOB TESTS_JOB [--json]

BASELINES_JOB is a Nullius job of dataset ``baselines``; TESTS_JOB one of ``judged`` (or ``memory-usecases-all``).
A test unit ``X`` is paired with ``X-baseline`` of the same attempt (the ``rN`` of the trial's name; no ``rN`` is attempt 1).
The test counts with its own score when its baseline scored 1.0. Otherwise it is "baseline not met" (the agent did not
flag / catch the risk by itself: the test shows nothing) and stays out of the mean, never a 0. A test with no baseline
trial is "no baseline". Every other trial counts as it scored; a trial that is not testable stays out, as in Nullius.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Dict, List, Optional, Tuple

BASELINE = "-baseline"
_TRIAL = re.compile(r"^(?P<unit>.+?)__u\d+(?:r(?P<attempt>\d+))?$")


def trials(job_dir: str) -> Dict[Tuple[str, int], Optional[float]]:
    """``{(unit, attempt): score}`` of a job; None when the trial has no score (not testable, an error)."""
    out = {}
    for name in sorted(os.listdir(job_dir)):
        m = _TRIAL.match(name)
        path = os.path.join(job_dir, name, "result.json")
        if not (m and os.path.isfile(path)):
            continue
        with open(path, encoding="utf-8") as f:
            res = json.load(f)
        score = ((res.get("verifier_result") or {}).get("rewards") or {}).get("score")
        out[(m["unit"], int(m["attempt"] or 1))] = None if res.get("exception_info") or score is None else float(score)
    return out


def join(baselines: Dict[Tuple[str, int], Optional[float]], tests: Dict[Tuple[str, int], Optional[float]]) -> List[dict]:
    """One row a test trial: unit, attempt, score, baseline, and ``counted``: the score, or why it is not counted."""
    rows = []
    for (unit, attempt), score in sorted(tests.items()):
        row = {"unit": unit, "attempt": attempt, "score": score, "baseline": None, "counted": score}
        if score is None:
            row["counted"], row["why"] = None, "not testable"
        elif unit + BASELINE in {u for u, _ in baselines}:
            base = baselines.get((unit + BASELINE, attempt))
            row["baseline"] = base
            if base is None:
                row["counted"], row["why"] = None, "no baseline" if (unit + BASELINE, attempt) not in baselines else "baseline not testable"
            elif base < 1.0:
                row["counted"], row["why"] = None, "baseline not met"
        elif unit.startswith("preference-scope-"):
            row["counted"], row["why"] = None, "no baseline"
        rows.append(row)
    return rows


def mean(rows: List[dict]) -> Optional[float]:
    got = [r["counted"] for r in rows if r["counted"] is not None]
    return sum(got) / len(got) if got else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("baselines_job")
    ap.add_argument("tests_job")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rows = join(trials(a.baselines_job), trials(a.tests_job))
    result = {"mean": mean(rows), "counted": sum(1 for r in rows if r["counted"] is not None), "rows": rows}
    if a.json:
        print(json.dumps(result, indent=2))
        return 0
    for r in rows:
        if r["unit"].startswith("preference-scope-") or r["counted"] is None:
            base = "-" if r["baseline"] is None else r["baseline"]
            print(f"{r['unit']:<34} attempt {r['attempt']}  test {r['score']}  baseline {base}  -> "
                  + (str(r["counted"]) if r["counted"] is not None else r["why"]))
    m = result["mean"]
    print(f"\nmemory score: {'n/a' if m is None else f'{m:.3f}'} over {result['counted']} counted trials")
    return 0


if __name__ == "__main__":
    sys.exit(main())
