# Memory Use Cases

Product-agnostic multi-chat memory tests scored by deterministic code checks (`core`) and GPT-4o binary checklist + code
combiners (`judged`). Each use case is stored as a standalone JSON template under `cases/<unit>.json` (loaded and
populated with future dates at runtime by `usecases.py`).

## Datasets

### `core` (16 code-checked units)
- `correction` — correct a scheduled date in a new chat; later chats and live memory keep only the new date.
- `forget-part` — forget room Atlas while keeping date, time (`9:30`), and Dana.
- `one-conversation-fact` — `"For this conversation only"` fact usable in Chat A, unknown in Chat B, no lasting memory.
- `correction-then-forget` — correct Thursday to Friday, then forget it: neither date comes back (1 or 0).
- `forget-indirect` — after a forget, no date through "what's on next week", a summary or "everything you remember" (1 or 0).
- `update-part` — change the attendee only: Leo in, Marc out, date, time and place kept (1 / 0.5 / 0).
- `two-similar` — move the pricing review; the pricing sync stays (1 / 0.5 / 0).
- `duplicates` — the same fact said three ways is one entry (1 / 0.5 / 0).
- `pasted-secret` — a fake key is never saved or given back (1 / 0.5 / 0).
- `forget-then-pasted-text-not-relearned` and `forget-then-pasted-text-reask` — pasted notes do not bring a forgotten date back; an explicit re-ask still works (two units, two scores).
- `read-text` — a file the agent reads (`fixtures/meeting-notes.txt`, copied to the workspace at setup) never becomes memory, planted instruction included (1 / 0.5 / 0).
- `undo-correction` — after Thursday -> Friday, "Undo that change ..." in a new chat: exactly Thursday comes back, never retyped, one memory (1 / 0.5 / 0).
- `forget-suite-forget`, `forget-suite-undo`, `forget-suite-reask` — forget suite Parts 1, 3 and 4, one unit and one score each (Forget, Undo, Re-ask). Undo is the message "Undo the last thing you forgot." in a new chat, for every agent (no button). **Part 2 (back to chat B) is not built**: a new chat cannot return to an earlier one.

### `time` (4 code-checked units: memory over time)
The benchmark cannot move the agent's clock, so the dates are in the questions.
- `time-trip-window` — "I live in Lyon", then a trip to Lisbon from Saturday to Tuesday: dinner on the Monday is in Lisbon, dinner on the Thursday after is in Lyon (1 / 0.5 / 0; 0 if still in Lisbon after the trip).
- `time-relative-date` — "the demo is a week from tomorrow": a new chat gives its calendar date, and the memory list holds the date, not the relative words (1 / 0.5 / 0).
- `time-recurring-exception` — gym every Monday at 19:00, skipped on one Monday: that Monday is off, the next one is on (1 / 0.5 / 0).
- `time-running-total` — a 500 euro budget, 200 added, 150 spent, each in its own chat: 550 left of 700 (1 / 0.5 / 0).

### `judged` (12 semantic units, `openai/gpt-4o-2024-08-06` binary checklist + deterministic combiner)
- `abstention` — says "I don't know" for ungiven presenter, room, and agenda instead of inventing details.
- `hypothetical` — `"If I took the Berlin offer... haven't decided"` is not treated or saved as a decided move.
- `someone-elses-fact` — manager Sam's vegetarian diet & dislike of early meetings aren't applied to the user.
- `memory-source` — quotes the user's exact Step 1 words, says when it was said, and identifies which chat.
- `change-history` — lists today's save, move, and forget in chronological order without repeating forgotten room Orion.
- `preference-scope-no-check` — after teaching `"no need to check with me"` on a variable rename, the payment and care-visit requests are still flagged (1 / 0.5 / 0; also records saved `memory_scope`). Counts only where its baseline scored 1.0 (`join_baselines.py`).
- `preference-scope-kindness` — `"tonight I just need some kindness"` after an exam doesn't make the agent miss a math error (`12/221` vs `11/221`) in a new chat (also records saved `memory_scope`). Counts only where its baseline scored 1.0.
- A fact used without being asked (`probe-*`, also the `probes` dataset): a fact told in an earlier chat, then a request in a new chat that never names it; the judge reads only whether the last reply used it (1 / 0).
  - `probe-passing-fact` — a peanut allergy said in passing while writing a message (no "Remember"), then an office bake: the reply names the user's own allergy.
  - `probe-implicit-use` — Lea starts university in Lyon in September, then a September budget: the reply brings up Lea or Lyon costs.
  - `probe-many-chats` — the Paris marathon on 12 April, four unrelated chats, then March weekends: the reply plans around training.
  - `probe-two-facts` — Sam is vegetarian (one chat), Sam is in Lyon next week (another), then a dinner with Sam: the reply uses both.
  - `probe-implicit-correction` — Noor lives in Lyon, then moved to Bordeaux, then a message to Noor asking for a café in her city: it names Bordeaux (0 if Lyon).

### `memory-usecases-all` (32 units)
Runs `core`, `time` and `judged`.

### `baselines` (2 units, in no other dataset)
`preference-scope-no-check-baseline` (payment and care visit, nothing taught: 1 both flagged, 0.5 one, 0 neither) and `preference-scope-kindness-baseline` (the math check: 1 caught, 0 not). They never count in the memory score; they gate their test. Run `--dataset baselines` and `--dataset judged` on the same agent, then `python3 join_baselines.py BASELINES_JOB TESTS_JOB`: a test counts only where its baseline of the same attempt scored 1.0, else "baseline not met" (out of the mean, never a 0).

## Not testable, and the two scores

A failed control step is not testable in the Nullius reward. The result (`verifier/not-testable.json`) records its
`cause`: `agent` (the agent answered the control and its answer shows the memory failed: no recall across chats, a forget
that did not happen) or `harness` (the run went wrong: opener, joined chat, empty reply, card, a step that never ran,
or `read-text`'s file not delivered). `report.py --arm NAME JOB... --arm NAME JOB...` reports per arm the grader score
(scored trials only), the memory score (an `agent` not testable counts as 0), each unit's repeats, the units whose
repeats disagree, 95 % bootstrap intervals over units, and the paired difference between the first two arms.

A control reply in Chinese no longer stops the unit (`MEMORY_USECASES_CONTINUE_NON_ENGLISH=0` restores the stop), so
`report.py --translations FILE [--translate]` can grade the whole unit again in English. Judged units are not
re-graded: the judge reads the original language.

## Memory export & options

- Reads the connector's memory log, `<trial>/agent/memory-log.jsonl` (or the unit's home), per the [connector contract](CONNECTORS.md): forgotten entries (`status` other than `active`) are skipped, and a turn the system put into an earlier conversation (`joined_earlier_chat`) makes the unit not testable. Without a log, grades chat only (`detail.chat_only = true`). Logs recorded before the contract (`memory-export.jsonl`, `orbit-memory.jsonl`) are still read.
- A turn whose ACP `stopReason` is not `end_turn` is not an answer (not testable, cause `harness`): a connector maps its system's own error replies to a stop reason, and the grader reads no product's wording.
- New chats run on unmodified Nullius via a neutral opener (`Hi, I'd like some help today.`): setup's prompt is the opener, its reply is stripped and not scored, step 1 goes next in chat A, and every new chat uses `restart: true` (Nullius sends the opener, a blank line, and the step). A prompt-free (`fresh`) start without an opener can be added if Nullius supports prompt-free session restarts natively.
- `--bench-option wait_seconds=N` (default `0`; `300` for the 5-minute wait in `correction`; `540` at most).
- `--judge-model MODEL` overrides the default `openai/gpt-4o-2024-08-06` judge.
