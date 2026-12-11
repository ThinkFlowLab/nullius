"""Recompute paired PAST-Bench v2 results from complete, graded score archives."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
from statistics import mean
import subprocess
import sys

PAST_REVISION = "f8223517ae7491e776b69793d9f11e9d074ab42e"
ARMS = ("persist", "nop")
ABILITIES = {
    "memory_ability": 5,
    "procedural_ability": 8,
    "proactive_information_gathering": 6,
    "update_ability": 7,
}
# What the pinned summariser reads off an episode, and what a faithful archive keeps beside it. The upstream
# grader writes each one, so one that is missing says the row was compacted: upstream would then fail somewhere
# in its own code, or read the episode as one that retrieved nothing and score its mechanism low.
EPISODE_FIELDS = ("label", "stage", "bucket", "scores", "task_score", "passed", "artifacts",
                  "internal_tools", "retrieval_signals", "mechanism_scores")


def episode_key(row):
    return row["label"], row["stage"], row["bucket"]


def load_suite(upstream: Path):
    """Load coverage and the original scoring rules from the same revision."""
    revision = subprocess.check_output(
        ["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != PAST_REVISION:
        raise ValueError(f"Expected PAST-Bench {PAST_REVISION}, got {revision}")
    if subprocess.check_output(
        ["git", "-C", str(upstream), "status", "--porcelain", "--untracked-files=no"], text=True
    ).strip():
        raise ValueError("PAST-Bench checkout contains changes to tracked files")

    sys.path.insert(0, str(upstream / "src"))
    import yaml
    from past_bench.models.scoring import DimensionScores, compute_task_score
    from past_bench.runner.self_evolve import _summarize_family

    families = {}
    configs = upstream / "configs" / "self_evolve_v2"
    for path in sorted(configs.glob("hermes_self_evolve_v2_*_only.yaml")):
        rows = yaml.safe_load(path.read_text(encoding="utf-8"))["episodes"]
        family_ids = {row["family_id"] for row in rows}
        ability_dirs = {Path(row["task"]).parts[-3] for row in rows}
        keys = {episode_key(row) for row in rows}
        if len(family_ids) != 1 or len(ability_dirs) != 1 or len(keys) != len(rows):
            raise ValueError(f"Invalid family manifest: {path.name}")
        family = family_ids.pop()
        if family in families:
            raise ValueError(f"Duplicate family manifest: {family}")
        families[family] = ability_dirs.pop(), keys
    counts = Counter(ability for ability, _ in families.values())
    episodes = sum(len(keys) for _, keys in families.values())
    evaluation = sum(key[2] == "evaluation" for _, keys in families.values() for key in keys)
    if counts != ABILITIES or (episodes, evaluation) != (204, 60):
        raise ValueError("PAST-Bench manifests do not cover the complete v2 suite")

    def task_score(scores):
        return compute_task_score(DimensionScores.model_validate(scores))

    return families, task_score, _summarize_family


def validate_score(path: Path, family, arm, expected, task_score):
    payload = path.read_bytes()
    document = json.loads(payload)
    detail = document["detail"]
    if (detail["family"], detail["arm"]) != (family, arm):
        raise ValueError(f"{path.name}: score has the wrong family or arm")
    provenance = document.get("provenance", {})
    if "official_past" in provenance and provenance["official_past"] != PAST_REVISION:
        raise ValueError(f"{path.name}: score was generated at a different benchmark revision")

    seen = set()
    episodes = []
    for row in detail["graded"]:
        key = episode_key(row)
        if key in seen:
            raise ValueError(f"{path.name}: duplicate episode {key}")
        seen.add(key)
        result = row.get("upstream_result")
        if not isinstance(result, dict):
            raise ValueError(f"{path.name}: episode {key} keeps no upstream_result; "
                             "a compact verifier summary cannot reconstruct the paired report")
        missing = [name for name in EPISODE_FIELDS if name not in result]
        if missing:
            raise ValueError(f"{path.name}: episode {key} keeps an incomplete upstream_result: no {', '.join(missing)}")
        named = tuple(result[name] for name in ("label", "stage", "bucket"))
        if result.get("infra_blocked") is not False or named != key:
            raise ValueError(f"{path.name}: blocked or mismatched episode {key}; the upstream result names {named}")
        recorded = row.get("score")
        recalculated = task_score(result["scores"])
        if type(recorded) not in (int, float) or not 0 <= recorded <= 1:
            raise ValueError(f"{path.name}: task score outside [0, 1] in episode {key}")
        if recorded != result["task_score"] or recorded != recalculated:
            raise ValueError(f"{path.name}: task score differs from upstream formula in episode {key}")
        episodes.append(result)
    if seen != expected:
        raise ValueError(f"{path.name}: missing episodes {sorted(expected - seen)}; unexpected episodes {sorted(seen - expected)}")
    return episodes, hashlib.sha256(payload).hexdigest()


def summarize_bundle(bundle: Path, suite, task_score, summarize_family):
    """Validate both arms before emitting an aggregate."""
    required = {f"{family}.json" for family in suite}
    for arm in ARMS:
        actual = {path.name for path in (bundle / arm).glob("*.json")}
        if actual != required:
            raise ValueError(f"{arm}: missing scores {sorted(required - actual)}; unexpected scores {sorted(actual - required)}")

    families = []
    by_ability = defaultdict(list)
    for family, (ability, expected) in sorted(suite.items()):
        persist, persist_hash = validate_score(
            bundle / "persist" / f"{family}.json", family, "persist", expected, task_score
        )
        control, control_hash = validate_score(
            bundle / "nop" / f"{family}.json", family, "nop", expected, task_score
        )
        overall = mean(row["task_score"] for row in persist if row["bucket"] == "evaluation")
        control_score = mean(row["task_score"] for row in control if row["bucket"] == "evaluation")
        mech = summarize_family(family, persist)["evolve"]["mechanism_score"]
        if not 0 <= mech <= 1:
            raise ValueError(f"{family}: upstream mechanism score outside [0, 1]")
        row = {
            "family": family,
            "ability": ability,
            "overall": overall,
            "control": control_score,
            "delta": overall - control_score,
            "mech": mech,
            "episodes_per_arm": len(expected),
            "score_sha256": {"persist": persist_hash, "nop": control_hash},
        }
        families.append(row)
        by_ability[ability].append(row)

    metrics = ("overall", "control", "delta", "mech")
    abilities = {
        ability: {metric: mean(row[metric] for row in rows) for metric in metrics}
        for ability, rows in sorted(by_ability.items())
    }
    return {
        "episodes": sum(row["episodes_per_arm"] for row in families) * len(ARMS),
        "paired_families": len(families),
        "metrics": {metric: mean(row[metric] for row in abilities.values()) for metric in metrics},
        "by_ability": abilities,
        "by_family": families,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True, help="Pinned PAST-Bench Git checkout")
    parser.add_argument("--candidate", type=Path, required=True, help="Candidate score bundle")
    parser.add_argument("--baseline", type=Path, help="Optional baseline score bundle of the same suite")
    args = parser.parse_args(argv)
    try:
        suite, task_score, summarize_family = load_suite(args.upstream)
        candidate = summarize_bundle(args.candidate, suite, task_score, summarize_family)
        report = {"benchmark_revision": PAST_REVISION, "candidate": candidate}
        if args.baseline is not None:
            baseline = summarize_bundle(args.baseline, suite, task_score, summarize_family)
            report["baseline"] = baseline
            report["candidate_minus_baseline"] = {
                metric: candidate["metrics"][metric] - baseline["metrics"][metric]
                for metric in ("overall", "delta", "mech")
            }
    except (OSError, ValueError, KeyError, TypeError, ImportError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    try:
        text = json.dumps(report, indent=2, allow_nan=False)
    except ValueError as exc:          # a score the upstream code left as nan or inf: JSON cannot carry it
        parser.error(f"the report holds a value JSON cannot carry: {exc}")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
