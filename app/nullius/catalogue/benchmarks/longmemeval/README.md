# Cleaned S lane

`manifest.py` freezes task selection without running an agent or model.
`lane.json` pins cleaned S (500 questions), upstream reader and grader code.
Smoke is six ability types plus one abstention question, seven questions total.
Full retains dataset order. Explicit cases retain caller order.

```sh
python app/nullius/catalogue/benchmarks/longmemeval/manifest.py \
  --dataset /path/to/longmemeval_s_cleaned.json \
  --upstream /path/to/LongMemEval \
  --scope smoke --units-out smoke.txt > smoke.json
```

Use `--scope full` for all 500, or `--scope cases --cases ID,ID`.
Changed dataset or reader/grader code, duplicate or unknown case IDs are refused.
The manifest contains IDs, categories and history sizes, never questions,
answers, evidence session choices or conversation text. Keep the dataset and
raw trial evidence outside the source tree.

## What it measures

`cap.memory/v1`: all timestamped sessions enter the native memory under test;
its recall, question and question date enter LongMemEval's upstream reader.
This measures memory retrieval plus the named reader. It does not establish
that a complete DigitalMate agent uses that memory.

The native path preserves user and assistant turns, dates and session order.
Some upstream questions repeat a session ID with different dates; retain both
occurrences. No reference answer, `has_answer` or `answer_session_ids` enters
the memory plan. Do not use those fields to select ordinary S or M history.
Oracle data and the `oracle` control are separate diagnostics.

## Execution prerequisites

DigitalMate's agent ACP client alone cannot run this Module benchmark.
A native Module must expose add/recall, preserve historical dates and prove
question isolation and deletion through its owning public interface.
An empty local home does not prove external memory was erased.

Reserve the runner before any paid run: one case first, then seven-question
smoke, agreed full, and the existing GAIA smoke regression. Each question gets
its own process, home, workspace and native namespace; no shared database.
Do not retry unknown write outcomes before reconciling the same operation.

The current limit is 900 seconds per add, recall and reader operation, not
per whole history ingestion. The ingest total, native model calls, tokens,
price estimate, provider context window, image digests and wall-time budget
must be measured and reserved before scheduling full. No cost is inferred
from character counts or catalogue claims.

The native-recall reader does not truncate. Record raw recall size and provider
rejection/timeouts explicitly. The Original setup has its own upstream 128k
window/truncation rules; its results are a different setup. Chain-of-note uses
800 output tokens; direct uses 500. A replacement reader or judge changes
comparability and must be named in run provenance.

The official judge receives empty answers and uses a `yes` substring parser.
Retain its raw reply; record empty answer, timeout, missing and unscored states
separately from quality. Do not adjust the grader to improve the score.

Quality begins in observation mode. Port proof, execution completeness and
quality are separate results. Every run archives summary, all case answers,
raw judge output, exchanges, model calls, config/provenance and failure logs.
No native result or port proof follows from generating this manifest.
