# PAST family selection and evidence

`manifest.py` exports selections without running an agent, service or judge.
It requires a clean Git checkout at `standard.json`'s tested upstream revision.
It preserves episode order, fresh sessions, history anchors, reflection flags,
home seeds and the episode time/step budgets. Cases are complete family IDs.

```sh
python app/nullius/catalogue/benchmarks/past-bench/manifest.py \
  --upstream /path/to/PAST-Bench --scope smoke --output smoke-manifest.json
python app/nullius/catalogue/benchmarks/past-bench/manifest.py \
  --upstream /path/to/PAST-Bench --scope isolated --output isolated-manifest.json
python app/nullius/catalogue/benchmarks/past-bench/manifest.py \
  --upstream /path/to/PAST-Bench --scope nop --output nop-manifest.json
python app/nullius/catalogue/benchmarks/past-bench/manifest.py \
  --upstream /path/to/PAST-Bench --scope full --output full-manifest.json
python app/nullius/catalogue/benchmarks/past-bench/manifest.py \
  --upstream /path/to/PAST-Bench --scope cases \
  --cases SM01_preference_adoption --output cases-manifest.json
```

The `isolated` and `nop` scopes are pinned to SM01, matching the smoke lane:
`isolated` keeps SM01's two evaluation episodes as two `.iso.<episode>` units;
`nop` keeps SM01's eight episodes as one `.nop` unit. The 26-family versions
remain dataset-level controls (`past-bench-isolated` / `past-bench-nop`) rather
than exporter scopes.

The supported full set contains 26 families, 204 episodes and 60 evaluation
episodes; smoke contains SM01's eight episodes, including two evaluation episodes.
Isolated runs select each evaluation episode as a separate unit, with a fresh
home and workspace. Nop selects the full family with workspace reset before each
episode. Nop does not establish that the agent's durable memory is disabled.

The JSON records hashes of episode tasks, fixtures and graders, upstream grader
code and the local adapter. Its `data` block pins the upstream revision and the
selection as a split (name, kind, family IDs, bucket counts and the driver's
`units`); `models` carries
the publisher's pinned judge and leaves the agent model explicitly
`NOT_CONFIGURED`; `execution` lists every case's publisher timeout and turn
budget, reports scheduling as `NOT_SCHEDULED`, and does not claim per-case
timeout enforcement in the driver; `images` names the sandbox image the default
agent needs with `digest: null` and `inspection: NOT_RUN`, because the exporter
never inspects, pulls or builds an image. Prompts, rubrics and expectations stay
out of the file. Keep it in a run's private archive with the actual model, judge
route, image digest, agent/runtime revisions and configuration. It grants no port
proof and is explicitly `NOT_RUN`.

## Reading a result

The driver retains the publisher's full episode grader result in
`detail.graded[].upstream_result`. It adds episode labels for matching and leaves
the original scores, artifacts, internal-tool records and mechanism metrics intact.
The [paired reporter](../../../../tools/past_bench/README.md) requires those records.
An empty internal-tool record remains empty: it is not evidence of memory usage.

`detail.scoring_complete=false` marks missing episodes, grading errors or a reported
infrastructure block. A reward alone does not establish complete execution.
Compare actual episode labels/counts against the selected manifest independently.
Failed service resets and failed or malformed audit responses raise before grading.
Official mock services are benchmark environment components; the evaluated agent
and model must still be the real agent and model.

## Fidelity limits to resolve for DigitalMate

The standard driver restores workspace anchors and does not restore an agent's
home. It keeps continue episodes in the same ACP session. The upstream instead
runs a fresh trial per episode and restores its supported persistence backend's
home at anchors. SM01 Near and Far both start from `sm01_post_learn`; a sequential
implementation where Far inherits Near is a different experiment.

The driver supplies empty artifact summaries to the publisher's grader, omitting
agent-internal memory, skill and session-search evidence. A verified public export
of real agent observations is required before mapping those fields. Grader caps
must remain in place while evidence is unavailable. Neither a tool list, a history
snapshot nor a deployed skill catalogue proves a model invoked a memory operation.

The upstream sends reflection only for an agent with a persistence backend and
enforces each task's time and step limit (normally 300 seconds and 20 turns).
The standard driver currently has a family-wide timeout and does not send those
reflections. Record these differences; do not claim paper-equivalent results.
