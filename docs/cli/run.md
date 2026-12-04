# Run a benchmark

One benchmark and one agent, Module, control or setup, into a job.

```bash title="Run"
nullius standard run <benchmark>[@version] <other> [--model M] [--dataset D] [--units FILE | --set NAME] [--limit N] [--start-with N|FILE|set:NAME|ids:ID,ID...] [-j N] \
    [--unsandboxed | --backend container|boat] [--option NAME=VALUE]... [--bench-option NAME=VALUE]... \
    [--price MODEL=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H][/TOKENS=INPUT,OUTPUT...]]... [--max-usd USD] [--max-usd-per-unit USD] [--timeout PHASE=SECONDS]... [--max-turns N] [--max-calls N] \
    [--constraint KEY=VALUE]... \
    [--served-by [MODEL=]SLUG[,SLUG...]]... [--reasoning [MODEL=]LEVEL]... [--exchanges whole|text|off] [--exchanges-max-mb N] \
    [--attempts K] [--retries N] [--remove-images] [--judge-model M] [--simulator-model M] [--name NAME] [--jobs DIR] [--provider P] \
    [--judge-provider P] [--simulator-provider P]
```

```bash title="Examples"
nullius standard run humaneval goose --model gpt-5-mini --limit 2 --unsandboxed
nullius standard run humaneval oracle --limit 6
nullius standard run humaneval oracle --units tasks.txt
nullius standard run humaneval oracle --set first-ten
nullius standard run humaneval oracle --start-with 10
nullius standard run locomo original --model gpt-3.5-turbo-4k
nullius standard run locomo model --model gpt-4o-mini
```

| Argument | Meaning |
| --- | --- |
| `<benchmark>` | `KEY` or `KEY@VERSION`; a fork is a version |
| `<other>` | `KEY` or `KEY@VERSION`; `nop` or `oracle`; `original` or `model` |
| `--model` | None for a control; `original` defaults to the paper's first |
| `--provider` | `anthropic`, `custom`, `openai` or `openrouter` |
| `--judge-provider`, `--simulator-provider` | The judge's, the simulated user's own provider and key; default `--provider`; `custom:ID` for a named endpoint. It must serve chat. A pin (`--served-by`) on a model both providers are asked is refused |
| `--dataset`, `--limit`, `-j` | One dataset, the first N units, N at a time |
| `--units FILE` | Only the units the file lists: [below](#a-list-of-units) |
| `--set NAME` | Only the units of a [task set](task-sets.md), in its dataset |
| `--start-with N\|FILE\|set:NAME\|ids:ID,ID...` | Plan the whole, start with some of it: [below](#plan-the-whole-start-with-some-of-it) |
| `--unsandboxed` | An agent runs as you; else `--backend container` |
| `--backend` | `local` (default); `container`, each unit in a container with its relay; or [`boat`](../standard.md#the-boat-backend), a VM per unit |
| `--boat-size` | Boat's VM size: `small` (default), `default`, `large`, `xlarge` |
| `--option NAME=VALUE` | An agent's or Module's option (repeatable); one the benchmark sets for every agent (`agent_options`) cannot be given another value |
| `--bench-option NAME=VALUE` | A benchmark's option (repeatable) |
| `--price MODEL=INPUT,OUTPUT[,CACHED,WRITE,WRITE_1H][/TOKENS=INPUT,OUTPUT...]` | This run's price for a model in USD per million tokens (repeatable), over your [price list](../settings/model-prices.md) |
| `--max-usd USD`, `--max-usd-per-unit USD` | A spending cap for the run, for each unit: [below](#a-spending-cap) |
| `--timeout PHASE=SECONDS`, `--max-turns N` | A unit's time limit for a phase, a conversation's most turns, forced: [below](#time-limits) |
| `--max-calls N` | The most model calls a unit's agent may make: [below](#a-cap-on-model-calls) |
| `--constraint KEY=VALUE` | What the machine allows the run (repeatable): `cpus`, `memory_mb`, `processes`, `cpu_set`, `concurrency`, `gpu_ids` (indices, empty for none); [constraints](../settings/run-hosts.md#constraints). A recipe passes each machine's own |
| `--served-by [MODEL=]SLUG[,SLUG...]` | On OpenRouter, the serving providers that may answer a model (repeatable): [below](#serving-providers) |
| `--reasoning [MODEL=]LEVEL` | How much a model reasons, on every call sent as it (repeatable): [below](#reasoning) |
| `--exchanges MODE`, `--exchanges-max-mb N` | What each unit's relay keeps of its agent's calls, and its bound ([below](#the-exchange-record)) |
| `--attempts K` | Each unit K times; `result.json` carries `pass_hat_k` |
| `--retries N` | Run a failed attempt again, up to N times: [below](#retries) |
| `--remove-images` | Remove each image the run pulls or builds when its last unit ends (never with `--attempts`); by default they stay for the next run |
| `--judge-model` | Instead of the official judge; on a benchmark with an experiment judge, runs it as this model |
| `--simulator-model` | Instead of the official simulated user |
| `--name` | The job's name |
| `--jobs` | Where jobs are written (default `jobs_standard/` relative to the current directory) |
| `--from-run` | Started by Nullius: `OPENAI_API_KEY` and `OPENAI_BASE_URL` only, and a role's own `NULLIUS_JUDGE_API_KEY`, `NULLIUS_JUDGE_BASE_URL` (`SIMULATOR` alike); saved settings unread |
| `--shard I/N`, `--launch` | One shard of a launch: [Shard and merge](shard-and-merge.md) |

| Rule | Detail |
| --- | --- |
| The pair must fit | Else refused, naming the missing port |
| The model | Refused when its provider's model list lacks it |
| Keys | Environment, then user `settings.json`; the agent never gets one |
| A data provider's token | `HF_TOKEN` from the environment, then Settings → Data providers, for a benchmark that declares Hugging Face; only its driver gets it. Not with `--from-run` |
| A control | No `--model`, no `--unsandboxed`; only a judge is called |
| Machine programs | An option needing them is refused without them |
| Progress | stderr, one line per stage (`[nullius] stage=install ...`, `stage=units n=10`, `stage=done`, `stage=refused`), also `progress.jsonl` |
| The job | Opens in the app |

## Time limits

Each phase of a unit has a time limit. `--timeout PHASE=SECONDS` (repeatable) forces one, the same for every participant, over the task's, the setup's, the benchmark's and the default.

| Phase | Default | A unit past it |
| --- | --- | --- |
| `setup` | The benchmark's `limits.setup_seconds`, else 600 s; an own image's `prepare` step its `seconds` | Environment setup error |
| `image` | 3600 s: an own image's pull or build | Environment setup error |
| `agent` | The task's `agent_seconds`, else the Original setup's `turn_seconds`, else `limits.turn_seconds`, else 900 s: the agent's whole work on the unit, every turn of a conversation and the simulated user's between them; each add and each recall of a Module (its reader has `limits.turn_seconds`); an Original setup's answerer; the oracle | Agent timeout; scored where the benchmark [scores the cut](#a-unit-cut-at-a-limit) |
| `verify` | The verify step's `seconds`, else the agent's default | Verifier error |
| `score` | The benchmark's `limits.score_seconds`, else 600 s: the driver's `score` | Verifier error |

`--max-turns N` caps a conversation's agent turns over `limits.turns` (default 20); the conversation is scored as it stands. `config.json` records what was forced under `standard.timeouts` and `standard.max_turns`.

## A cap on model calls

`--max-calls 60` lets a unit's agent make at most 60 model calls, the whole unit through, every turn of a conversation. Agents only: a Module run refuses it.

| Rule | Detail |
| --- | --- |
| What is counted | Each call the provider answered on the unit's agent route. A refused call (a 429, an error) is not one; the judge's and the simulated user's never are |
| Past it | The unit ends as `UnitCallCapError`, an Agent error, and is not checked, unless the benchmark [scores the cut](#a-unit-cut-at-a-limit). The run goes on |
| Not exact | Calls in flight together may pass it by the few already sent |
| The upstream's own | A step limit of the benchmark's (τ³-bench's `--max-steps`, an OSWorld agent's `--max_steps`) still holds; this cap is on top |
| The result | `config.json` records it under `standard.max_calls` |

## A unit cut at a limit

A benchmark that names a cut in `limits.scored_cuts` still scores an agent's unit that cut ends; elsewhere the cut stays an error. A unit where nothing moved, or whose last call the provider refused, stays an error.

| Cut | When |
| --- | --- |
| `time` | The agent's time ran out: its turn is cancelled and the unit scored. |
| `calls` | The cap refused the agent's next model call; the unit is scored at once. |
| `end` | The agent's turn went on 60 s after the benchmark's own loop ended. |

## The exchange record

`--exchanges whole` (default) saves each agent call in the trial's `.work/relay/exchanges/`, each part and picture once. Saving uses disk space, not extra model tokens. Prompts and pictures are stored as sent, unredacted; only the relay's key is cut out.

| Rule | Detail |
| --- | --- |
| `text` | Every call without the pictures' bytes, kept by their hash, type and size. |
| `off` | No exchange record: the call record in `agent/calls.jsonl` alone. |
| The bound | `--exchanges-max-mb`, 256 MB a unit by default; later calls are marked `cut`. |
| Not kept | The judge's and the simulated user's calls: their call record alone. |
| A request sent again | A recorded call sent K times, as it was or changed: [Replay a model call](replay.md) |
| The result | `config.json`: `standard.exchanges` and `standard.exchanges_max_mb`. |

## A spending cap

`--max-usd 5` stops a run at 5 USD and `--max-usd-per-unit 0.50` one unit at 0.50.

| Rule | Detail |
| --- | --- |
| Prices first | The [price list](../settings/model-prices.md) is fetched first; a model it lacks needs `--price`, else the run is refused. Offline and unpriced: no cap, and the run says so |
| What is counted | Each reply's cost, and an estimate for each call in flight |
| At the run's cap | The call that does not fit is refused by the relay (HTTP 402), and every call after it |
| Its units | One cut off is the outcome Spending cap, outside the adjusted rate; those not begun are not run |
| At a unit's cap | Its own calls and its simulated user's count, over all its tries; its judge's do not. A unit that reaches its cap is an Agent error; the run goes on |
| Not exact | A call that costs more than its estimate can take the spend past a cap by up to the difference |
| Cached input | Estimated as if not cached, so a unit can be cut off short of its cap |
| The result | `result.json` carries `budget` |
| From the builder | *Limits*: one cap shared in equal parts by the run's jobs, and one per unit |
| Later runs | The job's one cap: each later run of the job has what the runs before it left ([Run tasks again](rerun.md)) |
| Shards | A shard's cap is its own: [Shard and merge](shard-and-merge.md) |

## Retries

`--retries N` (default: 0, or the benchmark's own; at most 9) runs a failed attempt again after the other units; the last try counts.

| Failure | Retried |
| --- | --- |
| Rate limit | After the [pause](../standard.md#a-run) |
| Provider, network or setup error; agent crash; setup timeout | Yes |
| Run or check out of time | Only if the provider was refusing the calls |
| Wrong key, spent credit, unavailable model, unsupported tools | No; the first stops the run |
| An agent's first call over the model's context window | No; three in a row stop the run |
| A setup this machine lacks, a missing secret, a cap reached, Stop, a unit a guard asked to stop, a full context window, failed task | No |

`conform` and `prove` retry a rate limit once. Chosen tasks of an ended job run again by hand: [Run tasks again](rerun.md).

## A list of units

`--units tasks.txt` runs only the units the file lists.

For LoCoMo, units remain conversations. A [task set](task-sets.md) can select questions
inside them: `--set NAME` keeps the full memory and asks and scores only those questions.


```text title="tasks.txt"
# one unit id a line, as the benchmark names it
HumanEval/0
HumanEval/12
```

| Rule | Detail |
| --- | --- |
| The file | One id a line, the spaces around it dropped; blank lines and lines that start with `#` are skipped |
| Refused before any unit starts | An id the dataset does not hold, the ids named; an id listed twice; a file that lists none |
| Order | The dataset's, whatever the file's; each unit keeps its place in the whole dataset (`HumanEval/12` is `u0012`) |
| With `--limit N` | The first N of the listed units, in the dataset's order |
| With `--shard I/N` | The listed units of that shard; `standard.shard.units_total` counts the listed units; `merge` compares the units each list holds and refuses shards whose lists differ, even with `--force` |
| The record | `config.json`: `standard.units_file`, the file's name, its sha256 and its units |
| Where it is read | On the machine the command runs on, from the directory it starts in |
| The builder | A recipe has no field for a list |
| A named list | A [task set](task-sets.md) keeps one, frozen: `--set NAME` |

## A suite

A suite is a fixed selection of tasks from several benchmarks, each at its pin (`nullius standard list` names them).
It runs from the builder: an ordinary run per member and participant, one after the other. `nullius standard run SUITE` is refused.

| Rule | Detail |
| --- | --- |
| Members | One per benchmark dataset, the Dataset step's choices. A launch names the ones it takes. Members that take an agent and members that take a Module run in launches of their own |
| Tasks | The suite's, as the task set `<suite>-<version>` of each benchmark, made at Run. Each run is bound to that list (`--set-hash`) and records the suite, its hash and its member (`--suite`) |
| As reviewed | Run takes the digest Review showed and refuses another. A run whose suite, list, benchmark or participant changed while it waited, or whose command is not the member, participant, model, limit, cap and backend reviewed, is refused at its turn: review the suite again |
| Agents | An agent runs the chosen members it fits: `nullius standard fit SUITE [--dataset MEMBER ...] [--backend B]`. Each other member that takes an agent is Unsupported for it: never run, recorded with its reason in each of its runs, never retried by Run the rest, and counted as misses in the Suite line of the suite's board alone ([Leaderboard](../field-guide.md#leaderboard)). An agent that fits none is refused |
| Checks | `nop` and `oracle` run on each member that declares them |
| A member that takes no agent | Runs its own procedure once, with the model |
| Backend | The suite's for a member, else the one an agent chosen needs, for every agent of that member, else the Where step's. Boat is refused for a member whose tasks boot VMs |
| Judge | Each member's own; the recipe's reaches only a member whose official judge is retired |
| Spending cap | One for the suite, shared by task count between the runs that pay, a paid judge's check included. Empty or 0: none. A run that cannot apply its share (no price for a model) is refused before it calls one |
| A run that fails | The next still starts |
| Stop suite | Stops the run under way; the runs waiting end `cancelled`. A Stop that cannot be saved stops nothing: stop it again |
| After a restart | A run whose plan cannot be read back holds the runs after it until none of its processes is left on this machine, then ends `failed`. One on a host is held until Stop suite |
| Run the rest | On the launch once it ended: a new launch of the runs that did not finish, each as reviewed. One at a time. Its cap is what the launch and its earlier rests left of the suite's, so they never spend more than it in all |
| Rerun, Delete | Refused until every run of the launch has ended; then each run is its own |
| Licences | One a member may need and Settings does not hold is named at Review; it is asked for as that member's tasks start |
| An older Nullius | Leaves a suite's runs alone |
| Where | This machine. The runs go into the suite's own workspace, `suite-<key>-<version>` |
| Key | A suite named as a benchmark is left out, and `nullius standard list` says so |

## Plan the whole, start with some of it

`--start-with` plans the whole run and starts with some of it; the rest stay planned, run later in the same job by [`rerun`](rerun.md).

| The start | Runs first |
| --- | --- |
| `N` | The plan's first N units, in its order |
| `FILE` | The units a file lists, as [a list of units](#a-list-of-units) |
| `set:NAME` | The units of a [task set](task-sets.md) of the run's dataset |
| `ids:ID,ID,...` | The units named, separated by commas with no space |

| Rule | Detail |
| --- | --- |
| Refused | A unit outside the plan, more units than it holds, another dataset's set, `--shard`, or a [VM benchmark on Boat](../standard.md#the-boat-backend). |
| Attempts | A unit begun gets all its `--attempts`; a unit not begun has none. |
| The record | `config.json` keeps the plan's size, `datasets[0].n_tasks`, and the start, `standard.start_with`. |
| The rates | Over the tasks run; the job's page and `runs show` say how many have run. |

## Serving providers

On OpenRouter one model is served by several providers. They may differ in precision, speed and price. `--served-by deepinfra` lets only DeepInfra answer the run's model; `--served-by m=deepinfra/fp8,together` lets DeepInfra's fp8 endpoint answer the model `m`, then Together when it cannot.

```bash title="One provider for the run's model"
nullius standard run humaneval goose --provider openrouter --model meta-llama/llama-3.3-70b-instruct --served-by deepinfra --unsandboxed
```

| Rule | Detail |
| --- | --- |
| A slug | As the model's page on OpenRouter names its provider: `deepinfra`, or a provider and its variant, a quantisation (`deepinfra/fp8`), a speed (`deepinfra/turbo`) or a region (`google-vertex/us-central1`). Several are tried in their order, and no other provider answers |
| Without `MODEL=` | The run's model. With it, any model the run calls: its judge, its simulated user, an option's embeddings |
| What is sent | `provider: {"order": [...], "allow_fallbacks": false}` on every request sent as that model, on every route, in place of the agent's own routing field. |
| Refused before any unit | A model whose provider is not `openrouter`; a model the run does not call; a slug that is empty, malformed or given twice; a model named twice |
| No provider can serve it | OpenRouter answers 404 (no endpoint found) and nothing else is tried; the call fails as any refused call does |
| The record | `config.json`: `standard.served_by`, the slugs by model. Each call in `agent/calls.jsonl`: `request.routing`, `request.routing_asked` when the agent sent its own, `reply.served_by`, `reply.end` and `reply.error` ([Who served a call](../standard.md#a-run)) |
| Who served the run | Each trial's `result.json`, `standard.served`, and the job's `result.json`, `served`: the answered calls of every route (the agent's, the judge's, the simulated user's, the benchmark's own relay's) by serving provider, those that named none, and for each pinned model `held`: `true` when every answered call names a provider that reads as a pinned slug, `unknown` when one names none or another name, `null` with no answered call. The tokens and the cost stay the agent's own calls' |
| What `held` reads | The provider's name alone: a reply names no endpoint variant, and `held` for `deepinfra/fp8` is true for any endpoint of `deepinfra`. A reply gives the provider's display name. Where that name is not the slug once lowercased, `held` reads `unknown` though the provider served the call (`Google` for `google-vertex`, `SambaNova` for `sambanova-turbo`) |
| Shards | `merge` refuses shards whose pins differ, unless `--force`; a model pinned differently in the merged shards reads `held: unknown` |
| The builder | *Model* step, **Served by** on each role's line whose provider is OpenRouter: the recipe's `served_by`, by field (`model`, `simulator`, `judge`), compiled into `--served-by` for each job that calls that model. |

## Reasoning

`--reasoning high` sets the run's model; `--reasoning m=off` the model `m`.

| Rule | Detail |
| --- | --- |
| A level | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`; `off`, `on` for a model that has no levels. A level the model does not offer is the provider's to refuse |
| What is sent | In place of the caller's own: on OpenRouter `reasoning: {effort}` (`{enabled}` for `on`, `off`); elsewhere `reasoning_effort` (Chat Completions), `reasoning.effort` (Responses), `output_config.effort` or `thinking` (Messages); `off` there removes the first two |
| An agent's own | An agent option or a benchmark option that sets reasoning wins: the builder compiles no `--reasoning` for that model |
| Refused before any unit | A model the run does not call; a model named twice; an unknown level |
| The record | `config.json`: `standard.reasoning`, the level by model. `merge` refuses shards whose levels differ, unless `--force` |
| The builder | *Model* step, a select on each model field's line, with the levels that model offers: OpenRouter's public model list, asked with no key. Greyed when the agent or the benchmark sets it, or the model has none (No reasoning). The recipe's `reasoning`, by field |

<div class="grid cards" markdown>

- [The standard](../standard.md#a-run)

    Unit by unit.

- [Prove a benchmark](prove.md)

    The controls first.

- [Shard and merge](shard-and-merge.md)

    Many machines.

</div>
