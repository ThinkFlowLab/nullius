# Fixing τ³-bench banking (banking_knowledge) tasks

- **How the dataset is built.** Each task folder is a copy made by the Harbor adapter from tau2-bench. The task is
  copied into `tests/config.json`, `environment/runtime-server/task_config.json` and `solution/`; the stored data
  (`db.json`) is not copied, it comes from the image.
- **The task is stored three times** in each task folder: `tests/config.json` (`task`, used by the grader),
  `environment/runtime-server/task_config.json` (`task`, used by the simulated customer and the tools) and
  `solution/solve.sh` (the actions the `oracle` agent replays). A fix to the expected actions or the customer's
  instructions edits all three; `expected_actions` and `reward_basis` in both JSON files follow
  `task.evaluation_criteria`.
- **The customer's script** is `task.user_scenario.instructions`. A new line states a fact the customer knows; the
  simulated customer may still not say it.
- **Stored data** (`db.json`) is inside the image, built from tau2-bench. A data fix adds the corrected file to
  `environment/` and `environment/runtime-server/` and a `COPY` line to both Dockerfiles, replacing
  `/opt/tau2-bench/data/tau2/domains/banking_knowledge/db.json`. Other tasks that use the same records must be
  checked and listed.
- **Grading:** with `DB` in `reward_basis` the expected actions are replayed and the final databases compared, so an
  argument the tool stores (amounts, names, free text) must match exactly. With `ACTION`, each expected action only has
  to appear once; order, count and success are not checked. `COMMUNICATE` checks that given texts were said to the
  customer. `NL_ASSERTION` is graded by an LLM judge in `tests/evaluate.py`; its model comes from
  `TAU2_NL_ASSERTIONS_MODEL`, so keep that the same in both arms.
- **Several accepted outcomes** (`lenient`): the grader above accepts one set of expected actions. A lenient fix is
  expressed as alternative accepted actions, for example a second action list that is also a pass. It needs a grader
  that supports it: a change to `tests/evaluate.py` in every task that uses it, written as an edit like any other and
  checked in step 5. Without such a grader, a point with several right outcomes is `no-fix`.
- **Run check (step 5)** with Harbor, on the fixed copy:

  ```bash
  harbor run -p WORK/fixed -a oracle
  harbor run -p WORK/fixed -a nop
  ```
