# Exit codes and output

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | done |
| 1 | unexpected error (a traceback), or (`standard`) a failed check: a `problem:` line of `list` or `check`, a broken suite included, a failed `conform` or `prove` check, a differing `fidelity` field, a trial `traces` cannot read |
| 2 | usage: bad flag or missing argument, or (`standard`) a refusal, or (`remote`) a recipe file it cannot read |
| 3 | input not found, or (`standard run`) a run that failed, and for a suite a member that fails, the failed jobs named last, or (`standard rerun`) a rerun that halted |
| 4 | an ambiguous job id, or (`flags`) invalid input or another dataset, or (`remote`) a refused or unreachable request, `run --follow` not ending `done`, `copy-back` with the job still on the host, or (`runs show --request`) a request that does not rebuild to the hash sent, or (`standard replay`, `study`) a call's request not whole in the record, or (`standard replay`) no send answered, or (`study`) a study not ending `done` without `--stop-after` |

`nullius migrate` exits 1 on invalid input or a destination conflict, with
a diagnostic and no planned files written. `--apply` performs the copy; the
default is a preview.

A refusal is one line on stderr, nothing partial written.
`conform` can write and exit 1: [Conform](conform.md).

## Output

| Rule | Detail |
| --- | --- |
| Streams | stdout for output, stderr for diagnostics; `--json` is one document |
| Job id | The job directory's name, everywhere |
| Secrets | Read commands make no model call and never print credentials. Job content is redacted |
| Writes | Reads write nothing, open no socket; the standard its jobs, and a user definition on `new`, `prove`, `conform`, `fidelity`; `replay` and `study` their own folder, `recount` a file in it; migration writes only with `--apply`; `flags` writes only the job's `failure-analysis.json` |
| Paid actions | `nullius remote judge JOB TRIAL` asks one trial; a whole job needs `--yes`; `standard replay` and `standard study` send only under their required `--max-usd`, nothing on `--dry-run` |

<div class="grid cards" markdown>

- [Read jobs](read-jobs.md)

    The commands.

- [Pages from a shell](pages.md)

    Their pages.

</div>
