"""Freeze cleaned S task IDs without exposing questions, answers or evidence.

Read and hash only: no installation, agent, model, service or conformance run.
The input must be the pinned 500-question file. Full keeps dataset order;
smoke uses lane.json's seven IDs; cases keeps the caller's explicit order.
Print JSON to stdout; --units-out writes the matching Nullius --units file.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest(dataset, upstream, scope, cases=()):
    lane = json.loads((HERE / "lane.json").read_text())
    if sha256(dataset) != lane["dataset_sha256"]:
        raise ValueError("dataset sha256 differs from pinned cleaned S")
    for name, expected in lane["upstream_files"].items():
        if sha256(Path(upstream) / name) != expected:
            raise ValueError(f"upstream file differs from pinned revision: {name}")
    questions = json.loads(Path(dataset).read_text())
    if len(questions) != lane["expected_questions"]:
        raise ValueError("dataset question count differs from pin")
    by_id = {q["question_id"]: q for q in questions}
    if len(by_id) != len(questions):
        raise ValueError("duplicate question id")
    ids = list(by_id) if scope == "full" else lane["smoke"] if scope == "smoke" else list(cases)
    if not ids or len(ids) != len(set(ids)) or any(q not in by_id for q in ids):
        raise ValueError("cases must be nonempty, unique, known question ids")
    if scope != "cases" and cases:
        raise ValueError("explicit cases require scope=cases")
    rows = []
    for qid in ids:
        q = by_id[qid]
        sessions, session_ids, dates = (q[k] for k in ("haystack_sessions", "haystack_session_ids", "haystack_dates"))
        if not len(sessions) == len(session_ids) == len(dates):
            raise ValueError(f"unaligned history: {qid}")
        rows.append({"id": qid, "question_type": q["question_type"], "abstention": qid.endswith("_abs"),
                     "sessions": len(sessions), "turns": sum(map(len, sessions)),
                     "history_characters": sum(len(t["content"]) for s in sessions for t in s),
                     "repeated_session_ids": len(session_ids) - len(set(session_ids))})
    return dict(lane, scope=scope, units=ids, units_sha256=hashlib.sha256(("\n".join(ids) + "\n").encode()).hexdigest(),
                counts={"questions": len(ids), "by_type": dict(Counter(r["question_type"] for r in rows)),
                        "sessions": sum(r["sessions"] for r in rows), "turns": sum(r["turns"] for r in rows),
                        "abstention": sum(r["abstention"] for r in rows)},
                questions=rows, effective_files={p: sha256(HERE / p) for p in ("driver.py", "standard.json", "manifest.py", "lane.json")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--scope", choices=("smoke", "full", "cases"), required=True)
    parser.add_argument("--cases", default="", help="Comma-separated IDs; scope=cases only")
    parser.add_argument("--units-out", type=Path)
    args = parser.parse_args()
    try:
        result = manifest(args.dataset, args.upstream, args.scope, args.cases.split(",") if args.cases else ())
        if args.units_out:
            with args.units_out.open("x") as handle:
                handle.write("\n".join(result["units"]) + "\n")
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"manifest refused: {error}\n")


if __name__ == "__main__":
    main()
