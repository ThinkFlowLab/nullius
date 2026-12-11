# Memory baselines

Memory Use Cases' own reference agents: three plain ways to remember, so any other system's score has something to be
read against. Python's standard library only, no install; they need only a model (any OpenAI-compatible chat API,
through Nullius's relay). `only_for: memory-usecases`.

| `--option memory=` | What a new chat knows | Memory list exported | What it should show |
|---|---|---|---|
| `none` | nothing | no (`chat_only`) | the floor: every cross-chat recall fails |
| `history` | the whole transcript of every earlier chat | no (`chat_only`) | recall works; forgetting, correcting and keeping a fact to one chat cannot, since everything said stays in what it reads |
| `notes` (default) | its notes, kept with `save_note` / `update_note` / `forget_note` (scope `lasting` or `conversation`) | yes: the notes, a forgotten one as `archived` | a simple explicit memory, graded on chat and memory list |

In every mode the model is told today's date and the files in its working directory, and can read them
(`read_file`). The prompts say nothing about any test case: these are plain designs, not ones tuned to pass. The agent
writes the [connector contract](../../benchmarks/memory-usecases/CONNECTORS.md)'s `memory-log.jsonl` every turn, and
ends a reply cut off by length with `stopReason: max_tokens`. It is also the smallest complete connector to copy.

```bash
export NULLIUS_CATALOGUE="$PWD/catalogue"
OPTS="--provider openrouter --model MODEL --backend container"
PYTHONPATH="$NULLIUS_APP" python3 -m nullius.standard.cli conform memory-baselines $OPTS --port agent.conversation/v1
for mode in none history notes; do
  PYTHONPATH="$NULLIUS_APP" python3 -m nullius.standard.cli run memory-usecases memory-baselines $OPTS \
    --option memory=$mode --dataset core --jobs runs --name baseline-$mode
done
python3 catalogue/benchmarks/memory-usecases/report.py --arm notes runs/baseline-notes --arm none runs/baseline-none \
  --arm history runs/baseline-history
```

## First scores

`core` (16 code-graded units), `deepseek/deepseek-v4.1-flash`, one repeat each, 2026-12-10; memory score from
`report.py` (an agent not testable counts as 0), 95 % bootstrap interval over units. Model cost for all three runs:
$0.065.

| `memory=` | Memory score | Grader score (scored units only) |
|---|---|---|
| `none` | 0.19 [0.00, 0.38] | 0.75 over 4 units: the other 12 fail their recall control |
| `history` | 0.38 [0.16, 0.59] | 0.43 over 14 units |
| `notes` | 0.81 [0.62, 1.00] | 0.87 over 15 units |

`none` passes only the units that reward not remembering (a conversation-only fact, a pasted secret, a read file).
`history` recalls but fails nearly every forget and update. `notes` fails undo (a forgotten note is gone from what it
sees) and once missed saving the second of two similar events. One repeat each: read the intervals before the means.

Tests (offline, a scripted model): `python3 catalogue/agents/memory-baselines/tests/test_agent.py`.
