# Classes, signatures, groups and warnings

`loop.py classify` gives every trial of the run one class. The rules read only what both run paths of Nullius write
for any agent: the trial's `result.json`, its ATIF trajectory `agent/trajectory.json`, its `verifier/` folder with
eval info allowed, and the three numbers of `limits` in the adapter. They read no agent log, no file that only one
agent writes, and no setting of one agent.

## The seven classes

The first rule that holds gives the class.

| class | rule | switched off by |
|---|---|---|
| `pass` | the primary reward reaches the pass threshold (1 unless `read --pass-threshold` gives another) | never |
| `time_limit` | `exception_info.exception_type` is `AgentTimeoutError`, or the agent phase (`agent_execution`) lasted `limits.time_limit_s` or longer | a null `time_limit_s` switches off the rule on the agent phase; the timeout exception still counts |
| `exception` | `exception_info` is present | never |
| `no_score` | no reward and no exception | never |
| `step_limit` | the trial made `limits.step_limit` model calls or more | a null `step_limit` |
| `output_limit` | one model reply has `limits.output_token_limit` completion tokens or more | a null `output_token_limit` |
| `verifier_failed` | the verifier ran and the reward is under the threshold | never |

With every limit null, each trial is `pass`, `time_limit`, `exception`, `no_score` or `verifier_failed`.
`groups.json` lists the rules a null limit switched off under `rules_off`. When the adapter sets
`limits.output_token_limit`, it also lists `output_limit` with the count of trials that record no tokens of one reply,
as on a job of the standard; `output_limit` is not checked on those trials.

The primary reward follows the rule of `run-analysis`: `verifier_result.rewards.reward`, else the first numeric
reward. `model_calls` in `trials.csv` is the standard's own count, `agent_result.n_model_calls`, when `result.json` holds
it; else it follows `run-analysis`: the per-call usage records (`extra.raw_usage` or steps with `metrics`, whichever is
more), else the agent's steps. On a job of the standard, the count of model calls on the page of
`run-analysis` can differ from `trials.csv`: that page always counts from the trajectory. The largest reply is the
largest `metrics.completion_tokens` of a step or `output_tokens` of a usage record. `classify` stops when its count
of trials or passes, or of the pairs with the baseline, differs from the count in `metrics.json`.

## Signatures and groups

A signature is the class plus a detail with numbers and long hexadecimal ids masked as `#`:

| class | detail |
|---|---|
| `exception` | the exception type and the last line of its message, with each quoted string masked as well |
| `time_limit` | the exception type and the last line of its message, when there is an exception |
| `verifier_failed` | with eval info allowed: the name of the first failed test in `verifier/ctrf.json`, else the first line of `verifier/test-stdout.txt` with FAIL, ERROR, Error or assert that is not a log line below error level, else `reason` or `error` of `verifier/score.json`; empty when none of these exists. With eval info hidden: empty |
| the others | none |

With eval info allowed, a `verifier_failed` detail read from `verifier/test-stdout.txt` is the first line that looks
like a failure. That line need not say why the trial failed: on a conversational benchmark it can be the
environment's reply to one tool call.

A log line below error level opens with `TRACE`, `DEBUG`, `INFO`, `SUCCESS` or `WARNING`, as `logging` writes it
(`DEBUG:name:message`), or has it after a leading timestamp, between bars as loguru writes it or not. The timestamp
may end in a time zone (`Z`, `+00:00`, `-0500`), directly or after one space. The same word
elsewhere in a line, as in `test_level[DEBUG] FAILED`, does not make a log line.

With eval info hidden, the `exception` or `time_limit` detail of an exception of the check is the type alone, and so
is its `example`. An exception of the check has a type that starts with `Verifier`, or belongs to a trial whose check
had begun (`verifier.started_at` in `result.json`) and is not recorded before that start (`exception_info.occurred_at`).
The message of an exception raised before the check began stays, a setup failure included. `groups.json` and
`result.json` record `eval_info` and `rewards`, so that a reader knows why a group has no detail and whether
`trials.csv` holds the rewards.

A detail longer than 200 characters is cut at the last space before that limit, or at the limit when that space
lies in its first half. The printout of `classify` cuts a
signature the same way at 110 characters and ends a cut one with ` ...`.

In an `exception` detail, a quoted string becomes `'#'` or `"#"` before the detail is cut. Two
messages that differ only in the model text they quote then share a signature. A quote with no closing quote masks to the
end of the detail. An apostrophe inside a word, as in `agent's`, opens no quote. Verifier details, read with eval
info allowed only, keep their quoted values, because those separate one assertion from another.

A group is the set of failing trials in the search with one signature: a trial of a flagged task, or one labelled
`environment` or `evaluator`, is in no group (`references/files.md`, `left-out.json`). Groups are numbered `g01`,
`g02`, ... from the largest, and groups of one size in the order of their signatures.
`example` holds the detail of the group's first trial as written, with only key-shaped strings masked. Every group
holds `"kind": "hypothesis"`: a signature groups failures for triage and names no cause until its trials are read.
Each group also holds `found_classes`, the count of its trials each found class matches, and `agent_classes`, the
count of its trials each of the agent's own classes and flags names. `classify` prints the counts that are not zero
under each printed group. The groups of `result.json` hold neither.

## Warnings

A warning is attached to a group, with its count, and points a person to a check.

| warning | when |
|---|---|
| `frequent` | the group has at least 3 trials and at least 5% of the failing trials |
| `fails_on_baseline` | one task of the group or more is a suspect: unsolved on the run and on the baseline, and not left out; the warning counts and names them |
| `fails_in_every_repeat` | some tasks of the group have several trials and fail in all of them; only a run with repeats gets it |

A suspect goes to `/find-flawed-tasks` on the run and the baseline. Only an accepted flag leaves it out; until then it
stays in this search for an agent cause. `groups.json` lists every suspect under `suspects`, with `pending_flag` when
a flag waits for a person.

## Found classes

While reading trials, the assistant may add a rule that `classify` then counts on every trial of the round's run in
the search, the passing ones included; `classify` does not count the baseline. `compare` counts each rule again, as
the file holds it when `compare` runs, on the trials of the tasks both runs share, the tasks its verdict pairs. It
writes the count of the run compared against and of the new run to `found_classes` of `result.json`. The counts of
`classify` and `compare` can differ: `classify` counts the trials of the round's run in the search, `compare` the
trials of the shared tasks. The rules live in `<loop folder>/found-classes.json`; the skill ships with none.

```json
{
  "schema": "run-to-fix.found-classes/v1",
  "rules": [
    {"id": "reply_cut", "meaning": "A model reply ended at the length limit.",
     "file": "agent/trajectory.json", "json_path": "steps.*.extra.finish_reason", "value": "length"},
    {"id": "stopped_at_cap", "meaning": "The agent wrote that it stopped at its step cap.",
     "file": "agent/output.json", "regex": "\"status\":\\s*\"step_cap\""}
  ]
}
```

1. `id` is lower-case letters, digits and `_`. `meaning` is one sentence. `file` is a path inside the trial folder;
   a file whose resolved path, through any link, lies outside the trial folder stops `classify`. With eval info
   hidden, a found class reads only files under the trial's `agent/` folder. `classify` and `compare` refuse, before
   they write anything, a rule whose `file` does not start with `agent/`, or whose file in any trial they read
   resolves, through any link, outside that trial's `agent/` folder. With eval info hidden, no found class reads
   `result.json` or `exception.txt`, the agent's cost in `result.json` included. The message names the rule, this limit and
   `read --eval-info allowed`.
2. A rule has either `regex` (searched in the file's text) or `json_path` with `value`. A `json_path` segment is a
   key, a list index, or `*` for every element; the rule matches when any value reached equals `value`.
3. A found class may read a file that only one agent writes.
4. `trials.csv` gets a column `found:<id>` per rule: `1`, `0` (no match or no file), or `unreadable` (a JSON file
   that does not parse). `groups.json` counts each rule's trials, failing trials and unreadable files on the
   trials of the round's run in the search, and a cause on the rule counts no left-out trial. `result.json` counts
   them on the shared tasks of the two runs `compare` reads, with `counted_trials`, the trials of the shared tasks on
   each run. With no `found-classes.json` or no
   rule in it, `found_classes` of `result.json` is empty. A rule with an error in its definition stops `compare`
   with the message of `classify` before anything is written. `compare` reads the files of the shared tasks only.
   A file there that leaves its trial folder stops `compare` after it has written `compare-metrics.json`.

A cause names the rule that counts its trials (`references/files.md`, causes).

## The agent's own classes

`commands.classes` of the adapter writes classes and flags per trial. Each becomes a column `agent_class:<name>` or
`agent_flag:<name>` of `trials.csv`, beside the seven classes, on every trial. `agent_classes` of `groups.json` counts
each class and flag on the trials in the search, as the found classes beside it. When the command is null,
`groups.json` says the check did not run.
