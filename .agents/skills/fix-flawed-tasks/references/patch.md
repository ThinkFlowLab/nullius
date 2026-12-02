# Patch format

One file per task in `WORK/patches/`, named anything ending in `.json`:

```json
{"task": "<task folder name in the dataset>",
 "label": "strict | clarifying | lenient | easier | no-fix",
 "round": "blind | evidence-informed",
 "review": "agree",
 "quotes": [{"file": "<material file>", "text": "a sentence copied exactly"}],
 "decisions": ["one line per reviewer point: accepted or rejected, and why"],
 "edits": [{"file": "<path inside the task folder>", "old": "exact text, once", "new": "replacement"}]}
```

- `review` is set to `agree` only after the second reader agreed; `apply` refuses anything else.
- `task` is the task's folder name, one level, no path.
- `round` is optional; the default is `blind`.
- `quotes` are required for every label except `no-fix`. Each `text` is at least 15 characters (the same minimum as
  /find-flawed-tasks). It is matched with whitespace ignored, so line breaks may differ. `quotes[].file` is relative to
  `WORK/material/`; `edits[].file` is relative to the task folder.
- A fix needs at least one edit; a `no-fix` patch has none and records that the material does not settle the task.
- Every edit has `file`, `old` and `new`. `new` is always text. `old` is required: text that occurs exactly once in
  the file, or `null` to create a file that does not exist yet.
- Edits are plain text, so they work for any task format. When one fact lives in several files of a task (for example
  a copy of the task for the grader and one for another service), edit every copy; `references/<benchmark>.md` says
  where they are.
