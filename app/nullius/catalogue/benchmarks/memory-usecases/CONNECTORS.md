# Connecting an agent (contract v1)

Memory Use Cases runs any agent that remembers across conversations. The benchmark never names a product: everything
specific to one system lives in its connector. This page is what a connector must do.

## 1. Speak `agent.conversation/v1`

The connector is a Nullius agent entry (`catalogue/agents/<key>/agent.json`) that starts an ACP server and passes the
`agent.conversation/v1` conformance kit (`nullius.standard.cli conform <key> --port agent.conversation/v1`).

| ACP call | What the connector does |
|---|---|
| `session/new` | Starts a **new chat with the same memory**: the agent sees no earlier messages, but keeps whatever it saved. One agent instance serves every chat of a unit; the next unit starts from an empty memory. |
| `session/prompt` | Sends the text as one user message and returns the agent's answer as `agent_message_chunk` updates. |
| `stopReason` | `end_turn` when the reply is an answer. Anything else when it is not: `max_tokens` when the system ran out of room, `refusal`, `cancelled`. The benchmark never reads a product's error wording, so a connector must map its system's own error replies to a stop reason. |

A unit with files (`read-text`) puts them in the session's working directory before the first message of chat A and
removes them before chat B. A connector whose system reads files as attachments uploads what it finds there.

## 2. Optionally, write a memory log

Without a log the replies alone are graded and every result says `chat_only: true`. With one, the benchmark also checks
what the system saved, and whether each new chat really was new.

Append one JSON line per turn, in order (the opener's turn first), to `memory-log.jsonl` in `<trial>/agent/`, or in
`$HOME` when the agent runs in a container (the unit's home is mounted at `<trial>/.home/`). The schema is
[`memory-log.schema.json`](memory-log.schema.json); the reader is [`memory_log.py`](memory_log.py).

```json
{"turn": 3, "chat": "c-2", "joined_earlier_chat": false, "settled": true,
 "memory": [{"id": "m1", "text": "Design review is on Friday 11 December at 10:00.", "status": "active", "scope": "project"},
            {"id": "m0", "text": "", "status": "archived"}]}
```

| Field | Meaning |
|---|---|
| `turn` (required) | The turn's number, from 1. |
| `chat` | An id of the conversation the turn went to. Turns of one chat share it; a new chat has a new one. |
| `joined_earlier_chat` | True when the system put this turn into an earlier conversation instead of the new chat it was asked to start. The unit is then not testable. |
| `memory` | The saved memory list after the turn. `status`: `active`, or anything else (`archived`, `deleted`...) for a forgotten entry. `scope`: where it applies, in the system's words (`conversation`, `session`... mark a conversation-only memory). Leave the field out when the system cannot list its memory. |
| `settled` | False when the list was still changing when the connector stopped waiting. A system that saves in the background should wait until its list stops changing. |

A connector may add fields of its own (what was said, the reply, timings); the benchmark ignores them.

## 3. Options the benchmark gives

- `--bench-option new_chat_wait_seconds=N` waits N seconds before every new chat, for a memory that reads its store on
  a timer.
- `--bench-option wait_seconds=N` is the wait inside `correction` (a delayed re-ask).

## What the results mean

A result is `1` / `0.5` / `0`, or **not testable** with a `cause`: `harness` (the run went wrong: no answer, a joined
chat, a turn that did not end normally, a file not delivered) or `agent` (the agent answered a control step and its
answer showed the memory failed). `report.py` gives the grader score and the memory score, where an `agent` not
testable counts as 0. See the [benchmark README](README.md).

## Examples

- [`memory-baselines`](../../agents/memory-baselines/): the smallest complete connector (standard library only), and
  the benchmark's reference agents: no memory, full history, and notes kept with tools. Copy it to start.
- [`orbit-memory`](../../agents/orbit-memory/): a memory list with forgotten entries kept as `archived`, and a routing
  flag mapped to `joined_earlier_chat`.
- [`digitalmate-memory`](../../agents/digitalmate-memory/): a memory that saves in the background (waits until it
  settles), files sent as attachments, its "ran out of room" reply mapped to `max_tokens`, and versions of one entry.
- The offline fake agent in `tests/test_memory_usecases.py` writes the smallest complete log.
