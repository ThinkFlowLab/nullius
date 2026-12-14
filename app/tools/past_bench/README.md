# PAST-Bench v2 paired score report

Use this standalone tool to recompute Overall, paired Δ and Mech from complete,
previously graded PAST-Bench archives. It runs offline in the benchmark's Python
environment. Invoke it once with one score bundle, or pass two to compare runs.

## Inputs

Use a clean checkout of [Gen-Verse/PAST-Bench at the supported revision](https://github.com/Gen-Verse/PAST-Bench/tree/f8223517ae7491e776b69793d9f11e9d074ab42e).
Install that checkout in an isolated Python environment with
`python -m pip install -e /path/to/PAST-Bench`.

Each bundle holds one selected JSON score file per family and arm:

```text
scores/
  persist/<family_id>.json
  nop/<family_id>.json
```

Each file identifies `detail.family` and `detail.arm`. Each row of `detail.graded`
contains `label`, `stage`, `bucket`, `score` and the full `upstream_result` from
the publisher's episode grader. That result names the episode again (`label`,
`stage`, `bucket`) and keeps the grader's `scores`, `task_score`, `passed`,
`artifacts`, `internal_tools`, `retrieval_signals` and `mechanism_scores`: the
pinned summariser reads each of them, so a row that leaves one out is refused
rather than reported on with a mechanism score that reads low. Keep private
score bundles outside the repository.

**Nullius input compatibility.** The `past-bench` driver retains each original
grader result as `upstream_result` in `verifier/score.json`. Older runs with
compact rows omit it and cannot reconstruct Mech; the tool refuses those runs,
naming the episode. Check `detail.scoring_complete` and the selection manifest
before accepting a run: missing episodes and grader errors are not quality scores.
The `nop` arm's interpretation depends on the run's state-reset policy. See
the [PAST-Bench entry](../../../docs/benchmarks/supported/past-bench.md) for the
workspace-only control used by the standard setup.

## Run

From the Nullius repository root:

```sh
python app/tools/past_bench/report_past_bench.py \
  --upstream /path/to/PAST-Bench \
  --candidate /path/to/candidate-scores \
  --baseline /path/to/baseline-scores > paired-report.json
```

Omit `--baseline` for a single configuration. The tool checks the pinned
manifests for all 26 families, 204 episodes per arm and 60 evaluation episodes
per arm. It rejects missing, duplicate, blocked or mismatched episodes, then
recomputes task scores with the pinned scorer. The JSON output contains family
and ability results, input SHA-256 hashes and the aggregate metrics.

| Metric | Meaning |
| --- | --- |
| Overall | Mean evaluation task score for the persistence arm. |
| Control | Mean evaluation task score for the control arm (`nop`), under `metrics.control`. |
| Paired Δ | Persistence-arm evaluation task score minus the matched control-arm score. |
| Mech | The upstream five-factor mechanism score for the persistence arm. |

Families receive equal weight within each ability, then the four abilities
receive equal weight. With two bundles, `candidate_minus_baseline` gives the
difference between configurations for each of the three metrics.
