# Nullius: the manual for an assistant

Nullius runs AI evaluations and opens each score into its evidence. Read this manual before you use Nullius.

## Rules

- {evidence}
- NEVER start a run, a rerun, a replay, a study or a judge call before the user agrees. Each one spends model tokens and machine time.
- Before you report a rate, read the adjusted solve rate and the outcome counts. "Read a result" below gives the rules.
- Never stop a `nullius serve` that you did not start. It follows the user's runs.
- In a checkout of the Nullius repository, the installed `nullius` can be another version. Run the source from the repository root: `PYTHONPATH=app python3 -m nullius`.

## Install and serve

```bash
uv tool install nullius-eval
nullius serve
```

- `nullius serve` opens the web application on http://127.0.0.1:5057 and runs until it is stopped. To open job folders, give them: `nullius serve JOBS_DIR`.
- `nullius paths --json` prints where the settings, the data and the runs are.
- `nullius --version` prints the installed version.
- `nullius COMMAND --help` prints the options of a command.

## Read runs from a shell

These commands read files. They write nothing and send no model call.

| To get | Run |
| --- | --- |
| The job ids under a folder | `nullius runs list ROOT --json` |
| One job: trials, outcomes, rates | `nullius runs show ROOT JOB_ID --json` |
| One trial: checks, usage, steps | `nullius runs show ROOT JOB_ID TRIAL --json` |
| Two or more jobs on the same tasks | `nullius compare ROOT JOB_ID JOB_ID --matched --json` |
| The agents under a folder, ranked on the tasks they share | `nullius leaderboard ROOT --json` |
| The workspaces | `nullius workspace list --json` |

- `ROOT` is a folder that holds job folders. `JOB_ID` is a name that `nullius runs list` prints. `TRIAL` is a trial name that `nullius runs show` prints.
- `--json` prints one JSON document on stdout. Messages go to stderr.
- `unknown` in the outcome counts is an outcome: docs/field-guide.md#outcomes defines it and every other outcome.
- An exit code other than 0 has one meaning for each code: docs/cli/exit-codes.md.

{reading}

## Run a benchmark or a suite

- `nullius standard list` prints the benchmarks, agents, Modules and suites, and which pairs fit. Use each name exactly as it prints it, such as `tau3-bench`.
- `nullius standard fit BENCHMARK` prints what can run a benchmark, and why the rest cannot.
- The user starts a run from the Review step of the web application, or you run `nullius standard run` after the user agrees. Read `nullius standard run --help` first.
- `--max-usd USD` sets a spending cap; on a suite, each member has that cap: docs/cli/run.md#a-spending-cap. No command previews a run: after the user agrees, start with `--limit 1`.
- A suite runs with one command: `nullius standard run SUITE AGENT`. `--member BENCHMARK.DATASET` runs only that member. docs/cli/run.md#a-suite says what it runs and records.

## An action with no command

Some actions have a page and no command, such as deleting a launch. docs/cli/pages.md lists the page for each command and each action. Send the user to that page.

## A server over MCP

To use a Nullius server from an assistant over MCP:

1. Start the server: `nullius serve`.
2. Make a token: `nullius access create NAME --scope read`. It prints the token one time. A `read` token cannot start runs; `--scope run` can.
3. Add a stdio MCP server to the assistant: the command `nullius mcp`, with `NULLIUS_SERVER=http://127.0.0.1:5057` and `NULLIUS_TOKEN=TOKEN` in its environment. Example, for Claude Code: `claude mcp add nullius -e NULLIUS_SERVER=http://127.0.0.1:5057 -e NULLIUS_TOKEN=TOKEN -- nullius mcp`.

`nullius remote --help` prints the same requests as shell commands.

## Where to read more

- Every command, one page each: docs/cli/README.md.
- The terms, such as benchmark, agent, Module, suite, launch, run and trial: docs/concepts.md.
- Keys, model providers and every other setting: docs/settings/README.md.
- Machines and the sandbox: docs/settings/run-hosts.md and docs/settings/sandbox.md.
- Run options, limits and the spending cap: docs/cli/run.md.

## Workflows

Before you start a workflow, run `nullius skill NAME` and follow what it prints. Each workflow says what to report. In a workflow, `/NAME` means `nullius skill NAME`.

{workflows}
