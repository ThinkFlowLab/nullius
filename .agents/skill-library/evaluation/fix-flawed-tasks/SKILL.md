---
name: fix-flawed-tasks
description: Repair the flawed and ambiguous tasks of a benchmark into a new, versioned copy of the dataset, then measure the effect with a fixed-versus-original rerun. Use it after /find-flawed-tasks, to turn accepted task flags into fixes or a corrected version, or to learn how much of a score broken tasks cost.
---

# Fix tasks

Accepted task flags come in; a **fixed copy** of the dataset goes out, with every change justified by the benchmark's
own material and agreed by two independent readers. Then a rerun compares the fixed copy with the original, side by
side, with the same agent and grader. The original dataset is never touched.

Rules that hold throughout:

- **Documents decide.** A fix makes the task match what the benchmark's material requires. A point the material does
  not settle gets no fix: report it as `no-fix` instead of inventing a rule.
- **Blind to results.** A fixer and a reviewer see the task and the material, never runs, scores or conversations. If a
  round is chosen from an agent's failures, label it `evidence-informed` and report it on its own line.
- **Two readers agree.** A fix is applied only when a second, independent reader agrees; changes the reviewer asks for
  go back to the first reader. Unsure stays unchanged.
- **The answers stay here.** Nothing this skill reads or writes reaches an agent that is scored on the same benchmark.
- **The fixed copy is an experiment.** It never replaces the benchmark's official dataset.
- **Frozen before any run.** Fixes, labels and checks are hashed before anything is measured; afterwards a fix is only
  reverted by the rule in step 8, and both numbers are reported.
- **Code benchmarks are experimental.** A blind test on SWE-bench did not meet its marks. There the step 5 run check is
  required, read per test.

Below, `SKILL` and `PY` are the skill folder and the Python that `nullius skill fix-flawed-tasks` prints, `S` is
`SKILL/scripts/fix.py` and `WORK` a new folder outside the runs, agreed with the user.

## 1. Agree on the input

The input is the **accepted** flags only (the status column of `nullius flags list <root> <job id>`; leave pending
ones out) or a list of tasks the user names. Find the dataset the runs used and read `references/<benchmark>.md` if it
exists: it says where the task, the expected outcome, the grader and the material live. Optional: mix in a few
unflagged tasks and a few known-flawed ones, unlabelled, to count how often the fixer changes a sound task and how
often it misses a broken one.

Run `/check-terms` on the benchmark and stop on `differs`. The fixed copy is never shared under
`units.redistribute: false`, and never shared nor a catalogue version under `units.share_changes: false`: say so in
the report.

You build `WORK/material/`: the benchmark's documents a fixer may quote, such as its rules, policies and the task
texts. Copy, do not link. Every quote names its file by a path relative to this folder, as in /find-flawed-tasks step 4. It
is a different path from the file an edit changes, which is relative to the task folder.

## 2. Fix (first reader)

Give each task to a fixer: the strongest model you have, a separate subagent with its own folder. It gets this file,
`references/patch.md`, the task folder, `WORK/material/` and the brief below, and writes `WORK/proposals/<task>.json`
in the format of `references/patch.md`. A `sound` verdict gets no patch; list the task by name in the report.

1. From the material alone, decide `sound`, `flawed` (the expected outcome is wrong or cannot be reached) or
   `ambiguous` (the material supports more than one outcome, or the outcome depends on something the task leaves open).
2. If not sound, propose the smallest change, preferring the most local one: the expected outcome; a missing fact in
   the instructions of another party (a simulated user); stored data the task uses; accepting several outcomes (only
   when each one is supported by the material and the grader can accept several); or `no-fix`.
3. Quote the sentence that justifies the change, copied exactly, with its file.
4. A fix makes the task correct, not easier. A new line for a simulated party states a fact, never what the agent
   should do; it avoids words that name a tool option or argument; and the expected outcome must stay right if that
   party never says the line.
5. Label it: `strict` (outcome or data corrected), `clarifying` (missing fact stated), `lenient` (several outcomes
   accepted), `easier` (the fix also removes a hurdle or changes what is tested), `no-fix`.

## 3. Review (second reader)

A different strong model, same material, never the fixer's reasoning first: it forms its own verdict, then reads the
proposal and answers `agree`, `partly` (with the exact change) or `disagree`. Write `WORK/reviews/<task>.md`.
`partly` goes back to the fixer, who accepts or rejects each point in `decisions`; the revised patch goes back to the
reviewer once. If the answer is still `partly`, treat it as `disagree`. Only a patch the reviewer finally agrees with
gets `"review": "agree"` and goes to `WORK/patches/`. On `disagree` there is no patch, the task stays unchanged and it
is reported by name. A `no-fix` the reviewer disputes is reported the same way. `apply` refuses a patch without an
agreed review, a quote under 15 characters, and with `--material WORK/material` a quote that is not in the file it
names.

## 4. Apply

```bash
PY S apply <dataset folder> WORK/fixed --patches WORK/patches --material WORK/material
```

The dataset is copied to `WORK/fixed`, then every edit is applied. An edit names a file inside the task folder and an
`old` text that must occur exactly once; if any edit fails, nothing is written. `WORK/fixed/APPLIED.json` lists every
task, its label, its round and its edits. A task can be fixed in several rounds, each in a new copy: every round is
kept, with the number of the copy it was applied in.

## 5. Check

Run the benchmark's own runner on `WORK/fixed` twice: once with its reference-solution agent and once with a
do-nothing agent (for Harbor, the agents `oracle` and `nop`). `references/<benchmark>.md` gives the command. Prepare
the commands; the user launches them.

- `oracle` must pass every task.
- `nop` must pass none, except tasks whose correct outcome is to change nothing (for example a request the rules
  refuse). These are the nop exceptions: list them by name.
- A fixed task is `SAFE` if it passes `oracle` and fails `nop` (or is a nop exception), else `UNSAFE`. Where there is
  no reference solution, the task is unchecked.

Write the results into the copy as `WORK/fixed/CHECKS.json`, before freezing, so the manifest covers them:

```json
{"results": {"<task>": "SAFE"}, "nop_exceptions": ["<task>"], "unchecked": ["<task>"]}
```

All three keys are required; the lists may be empty. A task is either in `results` or in `unchecked`, not both.
`freeze` needs a result or an unchecked entry for every fixed task, and refuses a copy with an `UNSAFE` task: that
fix is blocked. It goes back to step 2, and the next `apply` writes to a new folder (`WORK/fixed2`): a copy is never
edited in place.

This check is required for every benchmark. Passing it is necessary, not sufficient: it cannot show that a fix is
right, that a flaw was missed, or that a change to text the control agents never read (a task description, a customer
script) is needed. For code benchmarks it is the only check that runs an edited test: read the result per test, not
per task, confirm from the test log that the edited test ran, and that it fails on the unchanged code.

## 6. Freeze

```bash
PY S freeze WORK/fixed
```

Writes `WORK/fixed/MANIFEST.json`: a hash per file, one hash for the whole copy, every round of each task (label,
round, copy) and the checks. Quote the hash in every report and run recipe. Refuses to overwrite an existing manifest:
a new round is a new copy (`apply` from the frozen copy keeps the earlier records and needs new checks). Before any run
and after it, check nothing moved:

```bash
PY S verify WORK/fixed
```

## 7. Measure

One run, two arms, same window: the agent on the fixed copy and the same agent on the original dataset, same agent
build and settings, same grader in both, the same number of tries per task. A try is one attempt of an agent at a
task; pass^k is the share of tasks where k tries all pass. Prepare the recipe; the user launches it.
Re-run attempts that failed for infrastructure reasons in both arms alike and report the counts.

## 8. Report

- The primary number, fixed in advance: the paired difference of pass^1 over all tasks, with its standard error over
  per-task differences. Also pass^k.
- Split by label, so that lenient and easier fixes do not inflate the headline: `strict` + `clarifying` is the
  headline split; unchanged tasks are the control and should show no difference.
- Any task that moves by half its tries or more, in either direction, gets a cause check. A fix is reverted only if
  its own change caused a drop. A revert is a new patch, applied from the frozen copy into a new folder, checked
  (step 5) and frozen again; the as-run number is always reported beside the new one.
- How often each new line for a simulated party was actually said.

Hand over: the manifest hash, the counts per label, by name the sound, no-fix, disagreed and disputed tasks, the nop
exceptions and the unchecked tasks, the models used, and that the fixed copy is an experiment.
